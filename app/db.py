"""SQLite: історія знімків + збереження стану сповіщень між перезапусками."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, List, Optional

from .models import InverterSnapshot

DB_PATH = Path(__file__).resolve().parent.parent / "data.sqlite3"

_lock = threading.Lock()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def init_db() -> None:
    with _lock, _connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS history (
                ts TEXT PRIMARY KEY,
                online INTEGER NOT NULL,
                grid_present INTEGER NOT NULL,
                grid_voltage REAL,
                pv_power REAL,
                grid_power REAL,
                battery_power REAL,
                load_power REAL,
                battery_soc REAL,
                battery_energy_kwh REAL,
                inverter_temp REAL,
                gen_voltage REAL,
                gen_frequency REAL
            )
            """
        )
        # Лог подій (сповіщень): коли і про що спрацював алерт — щоб потім
        # бачити точний час і значення (напр. температуру при перегріві),
        # бо текст у файловий лог не пишеться, а знімки історії короткі.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS event_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                message TEXT,
                muted INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS kv (
                key TEXT PRIMARY KEY,
                value TEXT
            )
            """
        )
        # Добові підсумки — один рядок на добу, зберігаються НАЗАВЖДИ
        # (на відміну від history, яку чистимо). Для сезонної статистики:
        #   hours_on_battery  — скільки годин будинок був без мережі;
        #   *_kwh             — добові лічильники інвертора (пік за добу = кінець доби);
        #   total_*_kwh       — лічильники «за весь час» на кінець доби.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS daily_summary (
                date TEXT PRIMARY KEY,
                hours_on_battery REAL NOT NULL DEFAULT 0,
                charge_kwh REAL,
                discharge_kwh REAL,
                import_kwh REAL,
                export_kwh REAL,
                consumption_kwh REAL,
                pv_kwh REAL,
                total_charge_kwh REAL,
                total_discharge_kwh REAL,
                updated_at TEXT
            )
            """
        )
        # Діагностичний лог «температура батареї ↔ ліміт струму заряду».
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS charge_temp_log (
                ts TEXT PRIMARY KEY,
                battery_temp REAL,
                charge_limit REAL,
                soc REAL,
                battery_current REAL,
                battery_power REAL,
                charging INTEGER
            )
            """
        )
        # Міграції: додаємо нові колонки до наявних таблиць, якщо їх ще немає.
        _ensure_column(conn, "daily_summary", "total_charger_kwh", "REAL")
        _ensure_column(conn, "history", "inverter_temp", "REAL")
        _ensure_column(conn, "history", "gen_voltage", "REAL")
        _ensure_column(conn, "history", "gen_frequency", "REAL")
        conn.commit()


def _ensure_column(conn: sqlite3.Connection, table: str, column: str,
                   decl: str) -> None:
    """Додати колонку, якщо її ще немає (проста міграція схеми)."""
    cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


# ----- key/value (стан сповіщень) -----

def kv_get(key: str, default: Any = None) -> Any:
    with _lock, _connect() as conn:
        row = conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
    if row is None:
        return default
    try:
        return json.loads(row["value"])
    except (json.JSONDecodeError, TypeError):
        return default


def kv_set(key: str, value: Any) -> None:
    with _lock, _connect() as conn:
        conn.execute(
            "INSERT INTO kv(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )
        conn.commit()


# ----- історія знімків -----

def add_history(snap: InverterSnapshot) -> None:
    with _lock, _connect() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO history
            (ts, online, grid_present, grid_voltage, pv_power, grid_power,
             battery_power, load_power, battery_soc, battery_energy_kwh,
             inverter_temp, gen_voltage, gen_frequency)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                snap.ts.isoformat(timespec="seconds"),
                int(snap.online),
                int(snap.grid_present),
                snap.grid_voltage,
                snap.pv_power,
                snap.grid_power,
                snap.battery_power,
                snap.load_power,
                snap.battery_soc,
                snap.battery_energy_kwh,
                snap.inverter_temp,
                snap.gen_voltage,
                snap.gen_frequency,
            ),
        )
        conn.commit()


def get_history(hours: int = 24) -> List[dict]:
    since = (datetime.now().astimezone() - timedelta(hours=hours)).isoformat()
    with _lock, _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM history WHERE ts >= ? ORDER BY ts ASC", (since,)
        ).fetchall()
    return [dict(r) for r in rows]


# ----- добові підсумки (вічні) -----

def roll_daily(snap: InverterSnapshot,
               prev_ts: Optional[datetime],
               prev_grid: Optional[bool],
               max_gap_seconds: float = 300.0) -> None:
    """Оновити підсумок за добу знімка.

    - hours_on_battery нарощуємо реальним інтервалом між знімками, якщо на
      попередньому знімку мережі не було (prev_grid=False). Великі прогалини
      (сервіс лежав > max_gap) ігноруємо, щоб не рахувати простій як «на батареї».
    - добові лічильники беремо через MAX: протягом доби вони лише зростають,
      опівночі скидаються, тож MAX за добу = значення перед скиданням (кінець доби).
    """
    add_hours = 0.0
    if prev_ts is not None and prev_grid is False:
        delta = (snap.ts - prev_ts).total_seconds()
        if 0 < delta <= max_gap_seconds:
            add_hours = delta / 3600.0

    day = snap.ts.date().isoformat()
    now_iso = snap.ts.isoformat(timespec="seconds")

    def v(x: Optional[float]) -> float:
        return float(x) if x is not None else 0.0

    with _lock, _connect() as conn:
        conn.execute(
            """
            INSERT INTO daily_summary
              (date, hours_on_battery, charge_kwh, discharge_kwh, import_kwh,
               export_kwh, consumption_kwh, pv_kwh, total_charge_kwh,
               total_discharge_kwh, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(date) DO UPDATE SET
              hours_on_battery    = hours_on_battery + excluded.hours_on_battery,
              charge_kwh          = MAX(charge_kwh,          excluded.charge_kwh),
              discharge_kwh       = MAX(discharge_kwh,       excluded.discharge_kwh),
              import_kwh          = MAX(import_kwh,          excluded.import_kwh),
              export_kwh          = MAX(export_kwh,          excluded.export_kwh),
              consumption_kwh     = MAX(consumption_kwh,     excluded.consumption_kwh),
              pv_kwh              = MAX(pv_kwh,              excluded.pv_kwh),
              total_charge_kwh    = MAX(total_charge_kwh,    excluded.total_charge_kwh),
              total_discharge_kwh = MAX(total_discharge_kwh, excluded.total_discharge_kwh),
              updated_at          = excluded.updated_at
            """,
            (
                day, add_hours,
                v(snap.daily_charge_kwh), v(snap.daily_discharge_kwh),
                v(snap.daily_grid_import_kwh), v(snap.daily_grid_export_kwh),
                v(snap.daily_consumption_kwh), v(snap.daily_pv_kwh),
                v(snap.total_charge_kwh), v(snap.total_discharge_kwh),
                now_iso,
            ),
        )
        conn.commit()


def roll_charger_total(day: str, total_kwh: float) -> None:
    """Зафіксувати лічильник зарядки «передано всього» (кВт·г) за добу.

    Лічильник монотонно зростає, тож беремо MAX за добу = значення на кінець
    доби. Місячне споживання авто рахуємо як різницю між кінцем сусідніх
    місяців (див. get_charger_monthly).
    """
    with _lock, _connect() as conn:
        conn.execute(
            """
            INSERT INTO daily_summary (date, total_charger_kwh, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(date) DO UPDATE SET
              total_charger_kwh = MAX(
                  COALESCE(total_charger_kwh, 0), excluded.total_charger_kwh),
              updated_at = excluded.updated_at
            """,
            (day, float(total_kwh), datetime.now().astimezone().isoformat(timespec="seconds")),
        )
        conn.commit()


def get_charger_monthly() -> List[dict]:
    """Місячне споживання авто (кВт·г) з накопичувального лічильника.

    Повертає найновіші місяці зверху. Споживання за місяць = значення
    лічильника на кінець місяця мінус на кінець попереднього. Для першого
    місяця з даними відлік іде від найранішого запису (частковий місяць).
    """
    with _lock, _connect() as conn:
        rows = conn.execute(
            "SELECT date, total_charger_kwh FROM daily_summary "
            "WHERE total_charger_kwh IS NOT NULL ORDER BY date ASC"
        ).fetchall()
    if not rows:
        return []
    month_end: dict = {}            # 'YYYY-MM' -> останнє значення за місяць
    for r in rows:
        month_end[r["date"][:7]] = float(r["total_charger_kwh"])
    baseline = float(rows[0]["total_charger_kwh"])
    out: List[dict] = []
    prev = baseline
    for ym in sorted(month_end.keys()):
        end_val = month_end[ym]
        out.append({
            "month": ym,
            "kwh": round(max(0.0, end_val - prev), 2),
            "total_end": round(end_val, 2),
        })
        prev = end_val
    out.reverse()                   # найновіші зверху
    return out


def log_charge_temp(ts: str, battery_temp, charge_limit, soc,
                    battery_current, battery_power) -> None:
    """Записати точку «температура ↔ ліміт струму заряду» (діагностика)."""
    charging = 1 if (battery_current is not None and battery_current < 0) else 0
    with _lock, _connect() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO charge_temp_log
              (ts, battery_temp, charge_limit, soc, battery_current,
               battery_power, charging)
            VALUES (?,?,?,?,?,?,?)
            """,
            (ts, battery_temp, charge_limit, soc, battery_current,
             battery_power, charging),
        )
        conn.commit()


def get_charge_temp_curve() -> List[dict]:
    """Крива: для кожного цілого °C — максимальний бачений ліміт заряду.

    MAX за температурним кошиком автоматично відкидає заниження ліміту при
    майже повному заряді (там струм ріжеться не через холод, а через SOC),
    бо найбільший ліміт у кошику трапляється при низькому/середньому SOC.
    """
    with _lock, _connect() as conn:
        rows = conn.execute(
            """
            SELECT CAST(ROUND(battery_temp) AS INTEGER) AS temp_c,
                   MAX(charge_limit) AS max_limit,
                   COUNT(*) AS samples
            FROM charge_temp_log
            WHERE battery_temp IS NOT NULL AND charge_limit IS NOT NULL
            GROUP BY temp_c
            ORDER BY temp_c ASC
            """
        ).fetchall()
    return [dict(r) for r in rows]


def get_charge_temp_log(hours: int = 48) -> List[dict]:
    since = (datetime.now().astimezone() - timedelta(hours=hours)).isoformat()
    with _lock, _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM charge_temp_log WHERE ts >= ? ORDER BY ts ASC", (since,)
        ).fetchall()
    return [dict(r) for r in rows]


def log_event(ts: str, message: str, muted: bool = False) -> None:
    """Записати подію (сповіщення) в лог: час + текст (+ чи було «mute»)."""
    # Прибираємо прості HTML-теги, щоб у лозі був чистий текст.
    clean = (message or "").replace("<b>", "").replace("</b>", "")
    with _lock, _connect() as conn:
        conn.execute(
            "INSERT INTO event_log(ts, message, muted) VALUES (?,?,?)",
            (ts, clean, 1 if muted else 0),
        )
        conn.commit()


def get_events(limit: int = 100) -> List[dict]:
    """Останні події (сповіщення), найновіші зверху."""
    with _lock, _connect() as conn:
        rows = conn.execute(
            "SELECT ts, message, muted FROM event_log ORDER BY id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
    return [dict(r) for r in rows]


def get_daily_summary(days: Optional[int] = None) -> List[dict]:
    """Добові підсумки, найновіші зверху. days=None — усі."""
    with _lock, _connect() as conn:
        if days is None:
            rows = conn.execute(
                "SELECT * FROM daily_summary ORDER BY date DESC"
            ).fetchall()
        else:
            since = (datetime.now().astimezone().date()
                     - timedelta(days=days)).isoformat()
            rows = conn.execute(
                "SELECT * FROM daily_summary WHERE date >= ? ORDER BY date DESC",
                (since,),
            ).fetchall()
    return [dict(r) for r in rows]


def purge_old(days: int = 14, event_days: int = 180) -> None:
    cutoff = (datetime.now().astimezone() - timedelta(days=days)).isoformat()
    ev_cutoff = (datetime.now().astimezone() - timedelta(days=event_days)).isoformat()
    with _lock, _connect() as conn:
        conn.execute("DELETE FROM history WHERE ts < ?", (cutoff,))
        # Події зберігаємо значно довше (вони дрібні й потрібні для діагностики).
        conn.execute("DELETE FROM event_log WHERE ts < ?", (ev_cutoff,))
        conn.commit()
