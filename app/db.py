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
                battery_energy_kwh REAL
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
        conn.commit()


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
             battery_power, load_power, battery_soc, battery_energy_kwh)
            VALUES (?,?,?,?,?,?,?,?,?,?)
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


def purge_old(days: int = 14) -> None:
    cutoff = (datetime.now().astimezone() - timedelta(days=days)).isoformat()
    with _lock, _connect() as conn:
        conn.execute("DELETE FROM history WHERE ts < ?", (cutoff,))
        conn.commit()
