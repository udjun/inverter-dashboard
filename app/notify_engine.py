"""Рушій сповіщень: визначає події та надсилає їх через notifier.

Гарантії:
  - зміна стану світла підтверджується N послідовними опитуваннями
    (LIGHT_CONFIRM_POLLS, типово 2) — захист від хибних спрацювань;
  - кожне сповіщення надсилається один раз (стан у SQLite, тож після
    перезапуску дублів немає);
  - під час «mute» події відстежуються, але не надсилаються.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Callable, List, Optional

from .config import Settings
from .models import InverterSnapshot, ScheduleResult
from .telegram.bot import Notifier

log = logging.getLogger("notify")


class Store:
    """Інтерфейс сховища стану (get/set)."""

    def get(self, key: str, default: Any = None) -> Any:  # pragma: no cover
        raise NotImplementedError

    def set(self, key: str, value: Any) -> None:  # pragma: no cover
        raise NotImplementedError


class DbStore(Store):
    def __init__(self) -> None:
        from . import db
        self._db = db

    def get(self, key: str, default: Any = None) -> Any:
        return self._db.kv_get(key, default)

    def set(self, key: str, value: Any) -> None:
        self._db.kv_set(key, value)


class DictStore(Store):
    """Сховище в пам'яті (для тестів)."""

    def __init__(self) -> None:
        self.data: dict = {}

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self.data[key] = value


def _fmt_duration(td: timedelta) -> str:
    total = int(td.total_seconds())
    if total < 0:
        total = 0
    h, rem = divmod(total, 3600)
    m = rem // 60
    if h and m:
        return f"{h} год {m} хв"
    if h:
        return f"{h} год"
    return f"{m} хв"


def _off_intervals(schedule, tz) -> list:
    """Повертає відсортований список злитих інтервалів відключення
    [(start_dt, end_dt), ...] з графіка, з точністю до півгодини.

    Статуси: ``no`` — немає світла всю годину [HH:00, HH+1:00];
    ``first`` — перші 30 хв [HH:00, HH:30]; ``second`` — другі 30 хв
    [HH:30, HH+1:00]. Суміжні/перехідні через добу блоки зливаються.
    """
    intervals = []
    for day in getattr(schedule, "days", None) or []:
        try:
            d = datetime.fromisoformat(day.date).date()
        except ValueError:
            continue
        base = datetime.combine(d, datetime.min.time(), tzinfo=tz)
        for slot in day.slots:
            if not slot.is_off:
                continue
            if slot.status == "first":
                s = base.replace(hour=slot.hour, minute=0)
                e = base.replace(hour=slot.hour, minute=30)
            elif slot.status == "second":
                s = base.replace(hour=slot.hour, minute=30)
                e = base.replace(hour=slot.hour, minute=0) + timedelta(hours=1)
            else:  # "no" — ціла година
                s = base.replace(hour=slot.hour, minute=0)
                e = s + timedelta(hours=1)
            intervals.append((s, e))
    intervals.sort()
    merged: list = []
    for s, e in intervals:
        if merged and s <= merged[-1][1]:
            if e > merged[-1][1]:
                merged[-1] = (merged[-1][0], e)
        else:
            merged.append((s, e))
    return merged


def _restore_time(schedule, now: datetime, tolerance_min: int = 20):
    """Час кінця планового блоку відключення, що охоплює ``now`` (момент
    зникнення світла). Невеликий допуск спереду — бо ДТЕК інколи вимикає
    за кілька хвилин до початку години. Якщо ``now`` не потрапляє у жодне
    планове відключення (позаплановий блекаут) — ``None``."""
    try:
        merged = _off_intervals(schedule, now.tzinfo)
    except Exception:  # графік у несподіваному форматі — просто без рядка
        return None
    tol = timedelta(minutes=tolerance_min)
    for s, e in merged:
        if (s - tol) <= now < e:
            return e
    return None


def _block_start_hm(slot) -> tuple:
    """Фактичний час початку відключення (година, хвилина) для слота, що
    відкриває блок.

    Статуси ``second``/``msecond`` означають «світла немає ДРУГІ 30 хв»,
    тобто відключення починається о HH:30, а не о HH:00. Для решти
    off-статусів (``no``, ``first``) блок починається на початку години.
    """
    minute = 30 if getattr(slot, "status", "") in ("second", "msecond") else 0
    return slot.hour, minute


class NotifyEngine:
    def __init__(self, settings: Settings, notifier: Notifier,
                 store: Optional[Store] = None,
                 event_sink: Optional[Callable[[str, str, bool], None]] = None):
        self.s = settings
        self.notifier = notifier
        self.store = store or DbStore()
        # Куди писати подію (час, текст, muted). У проді — db.log_event;
        # у тестах лишається None, тож БД не чіпаємо.
        self._event_sink = event_sink

    # ---- допоміжне ----
    def _is_muted(self, now: datetime) -> bool:
        mu = self.store.get("mute_until")
        if not mu:
            return False
        try:
            return now < datetime.fromisoformat(mu)
        except ValueError:
            return False

    def _emit(self, sent: List[str], text: str, muted: bool) -> None:
        # Подію фіксуємо завжди (навіть під mute) — щоб потім бачити час і
        # значення, напр. температуру при перегріві.
        if self._event_sink is not None:
            try:
                self._event_sink(self._now().isoformat(timespec="seconds"), text, muted)
            except Exception:  # noqa: BLE001 — лог подій не має ламати сповіщення
                log.exception("не вдалося записати подію в event_log")
        if muted:
            log.info("[mute] придушено: %s", text.replace("\n", " ")[:80])
            return
        self.notifier.enqueue(text)
        sent.append(text)

    def set_mute(self, minutes: int, now: Optional[datetime] = None) -> str:
        now = now or self._now()
        until = now + timedelta(minutes=minutes)
        self.store.set("mute_until", until.isoformat())
        return (f"🔕 Сповіщення вимкнено на {_fmt_duration(timedelta(minutes=minutes))} "
                f"(до {until.strftime('%H:%M')}).")

    def _now(self) -> datetime:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(self.s.timezone))

    # ---- головний виклик ----
    def process(self, snap: Optional[InverterSnapshot],
                schedule: Optional[ScheduleResult], now: Optional[datetime] = None) -> List[str]:
        now = now or self._now()
        muted = self._is_muted(now)
        sent: List[str] = []

        if snap is None or not snap.online:
            self._handle_connection(False, now, sent, muted)
            return sent

        self._handle_connection(True, now, sent, muted)
        self._handle_light(snap, now, sent, muted, schedule)
        self._handle_battery(snap, sent, muted)
        self._handle_battery_capability(snap, now, sent, muted)
        self._handle_system(snap, sent, muted, now)
        if schedule is not None:
            self._handle_reminder(schedule, now, sent, muted)
        return sent

    # ---- звʼязок із джерелом ----
    def _handle_connection(self, online: bool, now: datetime,
                           sent: List[str], muted: bool) -> None:
        notified = bool(self.store.get("conn_lost_notified", False))
        if online:
            self.store.set("last_online_ts", now.isoformat())
            if notified:
                self._emit(sent, "✅ Зв'язок із джерелом даних відновлено.", muted)
                self.store.set("conn_lost_notified", False)
            return
        last = self.store.get("last_online_ts")
        if not last:
            # перший запуск без даних — просто запам'ятати момент
            self.store.set("last_online_ts", now.isoformat())
            return
        try:
            gap = now - datetime.fromisoformat(last)
        except ValueError:
            gap = timedelta(0)
        if gap >= timedelta(minutes=self.s.connection_loss_minutes) and not notified:
            self._emit(sent, (f"⚠️ Втрачено зв'язок із джерелом даних "
                              f"(понад {self.s.connection_loss_minutes} хв)."), muted)
            self.store.set("conn_lost_notified", True)

    # ---- стан світла (з підтвердженням) ----
    def _handle_light(self, snap: InverterSnapshot, now: datetime,
                      sent: List[str], muted: bool,
                      schedule: Optional[ScheduleResult] = None) -> None:
        cur = bool(snap.grid_present)
        confirmed = self.store.get("light_confirmed_state")
        if confirmed is None:
            self.store.set("light_confirmed_state", cur)
            self.store.set("light_state_since", now.isoformat())
            self.store.set("light_candidate_state", None)
            self.store.set("light_candidate_count", 0)
            return

        if cur == confirmed:
            self.store.set("light_candidate_state", None)
            self.store.set("light_candidate_count", 0)
            return

        candidate = self.store.get("light_candidate_state")
        count = int(self.store.get("light_candidate_count", 0) or 0)
        if candidate == cur:
            count += 1
        else:
            candidate = cur
            count = 1
        self.store.set("light_candidate_state", candidate)
        self.store.set("light_candidate_count", count)

        if count >= self.s.light_confirm_polls:
            since_s = self.store.get("light_state_since")
            try:
                since = datetime.fromisoformat(since_s) if since_s else now
            except ValueError:
                since = now
            dur = _fmt_duration(now - since)
            self.store.set("light_confirmed_state", cur)
            self.store.set("light_state_since", now.isoformat())
            self.store.set("light_candidate_state", None)
            self.store.set("light_candidate_count", 0)
            volt = snap.grid_voltage
            if cur:
                msg = (f"🟢 <b>Світло з'явилося</b>\n"
                       f"Відключення тривало {dur}.")
                if volt:
                    msg += f"\nНапруга мережі: {volt:.0f} В."
            else:
                msg = (f"🔴 <b>Світло зникло!</b>\n"
                       f"Перед цим світло було {dur}.")
                restore = _restore_time(schedule, now) if schedule is not None else None
                if restore is not None:
                    msg += f"\n\nВідновлення по графіку {restore.strftime('%H.%M')}"
            self._emit(sent, msg, muted)

    def get_light_duration(self, now: Optional[datetime] = None) -> str:
        now = now or self._now()
        since_s = self.store.get("light_state_since")
        try:
            since = datetime.fromisoformat(since_s) if since_s else now
        except ValueError:
            since = now
        return _fmt_duration(now - since)

    # ---- батарея ----
    def _handle_battery(self, snap: InverterSnapshot, sent: List[str], muted: bool) -> None:
        soc = float(snap.battery_soc)
        fired = set(self.store.get("battery_fired", []) or [])
        changed = False
        for t in self.s.battery_thresholds:          # [30, 15] -> спадання
            if soc <= t and t not in fired:
                fired.add(t)
                changed = True
                kwh = snap.battery_energy_kwh
                extra = f" ({kwh} кВт·год)" if kwh is not None else ""
                self._emit(sent, (f"🪫 <b>Заряд батареї впав нижче {t}%</b>\n"
                                  f"Зараз: {soc:.0f}%{extra}."), muted)
        rec = self.s.battery_recovery_threshold
        if soc >= rec and fired:
            self._emit(sent, (f"🔋 <b>Батарея зарядилась вище {rec}%</b>\n"
                              f"Зараз: {soc:.0f}%."), muted)
            fired = set()
            changed = True
        if changed:
            self.store.set("battery_fired", sorted(fired, reverse=True))

    # ---- просідання спроможності батареї (відпадання модуля) ----
    def _handle_battery_capability(self, snap: InverterSnapshot, now: datetime,
                                   sent: List[str], muted: bool) -> None:
        """Раннє виявлення СПРАВЖНЬОГО відпадання модуля батареї (не плутати з
        «offline» у Solarman, що лише про зв'язок із хмарою). Дві незалежні
        від навантаження ознаки: різкий обвал SOC за один крок і падіння
        дозволеного BMS струму розряду нижче частки від базового."""
        if not getattr(self.s, "battery_capability_alert_enabled", True):
            return
        soc = snap.battery_soc

        # 1) Різкий обвал SOC за одне (суміжне, свіже) опитування.
        if soc is not None:
            prev = self.store.get("batt_prev_soc")
            prev_ts_s = self.store.get("batt_prev_soc_ts")
            recent = False
            if prev_ts_s:
                try:
                    gap = (now - datetime.fromisoformat(prev_ts_s)).total_seconds()
                    recent = 0 < gap <= 120   # лише між свіжими сусідніми знімками
                except ValueError:
                    pass
            if prev is not None and recent:
                drop = float(prev) - float(soc)
                if drop >= self.s.battery_soc_jump_drop_pts:
                    self._emit(sent, (
                        "⚠️ <b>Різкий обвал заряду батареї</b>\n"
                        f"SOC стрибнув {float(prev):.0f}% → {float(soc):.0f}% за один крок — "
                        "це не від навантаження. Імовірне відпадання модуля батареї "
                        "або збій BMS. Перевірте модулі (живлення/автомати/шлейф зв'язку)."),
                        muted)
            self.store.set("batt_prev_soc", float(soc))
            self.store.set("batt_prev_soc_ts", now.isoformat())

        # 2) Падіння дозволеного струму розряду відносно базового (максимуму).
        lim = snap.bms_discharge_current_limit
        if lim is not None and lim > 0:
            base = float(self.store.get("batt_dischg_limit_baseline", 0) or 0)
            if lim > base:
                base = float(lim)
                self.store.set("batt_dischg_limit_baseline", base)
            fired = bool(self.store.get("batt_dischg_low_fired", False))
            ratio = self.s.battery_dischg_limit_drop_ratio
            # Оцінюємо лише коли базовий ліміт значущий і SOC не біля нуля
            # (там BMS ріже струм штатно, не через відпадання модуля).
            evaluable = (base >= self.s.battery_dischg_limit_min_baseline
                         and (soc is None or soc >= self.s.battery_dischg_limit_min_soc))
            if evaluable and not fired and lim <= base * ratio:
                self.store.set("batt_dischg_low_fired", True)
                self._emit(sent, (
                    "⚠️ <b>Батарея втратила потужність розряду</b>\n"
                    f"Дозволений струм розряду впав до {float(lim):.0f} А "
                    f"(було до {base:.0f} А). Імовірне відпадання модуля батареї — "
                    "перевірте модулі (живлення/автомати/шлейф зв'язку BMS)."), muted)
            elif fired and lim >= base * (ratio + 0.2):
                # відновилось із гістерезисом — скидаємо прапорець
                self.store.set("batt_dischg_low_fired", False)

    # ---- перегрів / напруга мережі (латч із гістерезисом) ----
    def _latch(self, key: str, fire: bool, clear: bool, make_msg, sent, muted,
               cooldown_minutes: int = 0, now: Optional[datetime] = None) -> None:
        fired = bool(self.store.get(key, False))
        if not fired and fire:
            self.store.set(key, True)
            # Кулдаун: якщо нещодавно вже слали це сповіщення — мовчимо
            # (латч ставимо, щоб не слати на кожному опитуванні).
            if cooldown_minutes > 0:
                now = now or self._now()
                last_s = self.store.get(key + "_last_ts")
                if last_s:
                    try:
                        if (now - datetime.fromisoformat(last_s)).total_seconds() < cooldown_minutes * 60:
                            return
                    except ValueError:
                        pass
                self.store.set(key + "_last_ts", now.isoformat())
            self._emit(sent, make_msg(), muted)
        elif fired and clear:
            self.store.set(key, False)

    def _handle_system(self, snap: InverterSnapshot, sent: List[str], muted: bool,
                       now: Optional[datetime] = None) -> None:
        it = snap.inverter_temp
        if it is not None:
            warn = self.s.inverter_temp_warn_c
            self._latch("sys_inv_overheat", it >= warn, it < warn - 3,
                        lambda: (f"🌡️ <b>Інвертор перегрівається</b>\n"
                                 f"Температура {it:.0f}°C (поріг {warn}°C)."), sent, muted)
        bt = snap.battery_temp
        if bt is not None:
            warn = self.s.battery_temp_warn_c
            self._latch("sys_batt_overheat", bt >= warn, bt < warn - 3,
                        lambda: (f"🌡️ <b>Батарея перегрівається</b>\n"
                                 f"Температура {bt:.0f}°C (поріг {warn}°C)."), sent, muted)
        if snap.grid_present and snap.grid_voltage is not None:
            v = snap.grid_voltage
            vmax, vmin = self.s.grid_voltage_max, self.s.grid_voltage_min
            cd = self.s.grid_voltage_alert_cooldown_minutes
            self._latch("sys_grid_v_high", v > vmax, v <= vmax - 3,
                        lambda: (f"⚡ <b>Висока напруга мережі</b>\n"
                                 f"{v:.0f} В."), sent, muted,
                        cooldown_minutes=cd, now=now)
            self._latch("sys_grid_v_low", v < vmin, v >= vmin + 3,
                        lambda: (f"⚡ <b>Низька напруга мережі</b>\n"
                                 f"{v:.0f} В."), sent, muted,
                        cooldown_minutes=cd, now=now)
        else:
            # немає мережі — скидаємо прапорці напруги
            self.store.set("sys_grid_v_high", False)
            self.store.set("sys_grid_v_low", False)

    # ---- нагадування про планове відключення ----
    def _handle_reminder(self, schedule: ScheduleResult, now: datetime,
                         sent: List[str], muted: bool) -> None:
        if schedule is None or not schedule.days:
            return
        reminder = self.s.outage_reminder_minutes
        sent_keys = set(self.store.get("reminder_sent", []) or [])
        keep: set = set()
        changed = False
        for day in schedule.days:
            try:
                day_date = datetime.fromisoformat(day.date).date()
            except ValueError:
                continue
            prev_off = False
            for slot in day.slots:
                block_start = slot.is_off and not prev_off
                prev_off = slot.is_off
                if not block_start:
                    continue
                sh, sm = _block_start_hm(slot)
                start_dt = datetime.combine(day_date, datetime.min.time(),
                                            tzinfo=now.tzinfo).replace(hour=sh, minute=sm)
                delta = (start_dt - now).total_seconds() / 60.0
                start_label = f"{sh:02d}:{sm:02d}"
                key = f"{day.date}|{start_label}"
                if day_date >= now.date():
                    keep.add(key)
                if 0 < delta <= reminder and key not in sent_keys:
                    sent_keys.add(key)
                    changed = True
                    self._emit(sent, (f"⏰ <b>За {int(round(delta))} хв планове відключення</b>\n"
                                      f"О {start_label} (черга {schedule.queue})."),
                               muted)
        # прибрати застарілі ключі (минулі дні)
        pruned = [k for k in sent_keys if k.split("|")[0] in {d.date for d in schedule.days}]
        if changed or len(pruned) != len(sent_keys):
            self.store.set("reminder_sent", pruned)


class OutageReminder:
    """Окрема, незалежна гілка сповіщень: лише нагадування «за N хв до
    відключення» для іншого графіка/адреси, у свій канал (свій notifier).

    Дедуплікація — у SQLite під власним ключем (key_prefix), тож після
    перезапуску дублів немає. Жодних інших типів сповіщень не надсилає.
    """

    def __init__(self, notifier: Notifier, reminder_minutes: int,
                 timezone_name: str, label: str = "", queue: str = "",
                 key_prefix: str = "reminder2", store: Optional[Store] = None):
        self.notifier = notifier
        self.reminder_minutes = reminder_minutes
        self.tz = timezone_name
        self.label = label
        self.queue = queue
        self.key = f"{key_prefix}_sent"
        self.store = store or DbStore()

    def _now(self) -> datetime:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(self.tz))

    def process(self, schedule: Optional[ScheduleResult],
                now: Optional[datetime] = None) -> List[str]:
        sent: List[str] = []
        if schedule is None or not schedule.days:
            return sent
        now = now or self._now()
        sent_keys = set(self.store.get(self.key, []) or [])
        changed = False
        where = f" ({self.label})" if self.label else ""
        for day in schedule.days:
            try:
                day_date = datetime.fromisoformat(day.date).date()
            except ValueError:
                continue
            prev_off = False
            for slot in day.slots:
                block_start = slot.is_off and not prev_off
                prev_off = slot.is_off
                if not block_start:
                    continue
                start_dt = datetime.combine(day_date, datetime.min.time(),
                                            tzinfo=now.tzinfo).replace(hour=slot.hour)
                delta = (start_dt - now).total_seconds() / 60.0
                k = f"{day.date}|{slot.start}"
                if 0 < delta <= self.reminder_minutes and k not in sent_keys:
                    sent_keys.add(k)
                    changed = True
                    when = "сьогодні" if day_date == now.date() else "завтра"
                    msg = (f"⏰ <b>За {int(round(delta))} хв планове відключення</b>{where}\n"
                           f"О {slot.start} ({when}).")
                    self.notifier.enqueue(msg)
                    sent.append(msg)
        # прибрати ключі минулих днів
        valid_dates = {d.date for d in schedule.days}
        pruned = [k for k in sent_keys if k.split("|")[0] in valid_dates]
        if changed or len(pruned) != len(sent_keys):
            self.store.set(self.key, pruned)
        return sent
