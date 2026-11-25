"""Фоновий поллер: опитує джерело кожні POLL_INTERVAL_SECONDS, пише історію,
оновлює графік і передає дані рушію сповіщень. Помилки джерела не зупиняють
цикл — опитування триває, а збій трактується як втрата зв'язку."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, date
from typing import Optional

from . import db
from .config import Settings
from .models import InverterSnapshot, ScheduleResult
from .notify_engine import NotifyEngine
from .schedule.base import ScheduleProvider
from .sources.base import InverterSource
from .telegram.bot import TelegramBot

log = logging.getLogger("poller")


class Poller:
    def __init__(self, settings: Settings, source: InverterSource,
                 schedule_provider: ScheduleProvider, engine: NotifyEngine,
                 telegram: Optional[TelegramBot] = None,
                 schedule2_provider: Optional[ScheduleProvider] = None,
                 reminder2=None, charger=None):
        self.s = settings
        self.source = source
        self.schedule_provider = schedule_provider
        self.engine = engine
        self.telegram = telegram
        # Другий, незалежний графік + нагадування в окремий канал.
        self.schedule2_provider = schedule2_provider
        self.reminder2 = reminder2
        # Контролер зарядки EV (блокує зарядку на час відключення).
        self.charger = charger
        self.latest: Optional[InverterSnapshot] = None
        self.latest_error: Optional[str] = None
        self.latest_schedule: Optional[ScheduleResult] = None
        self.latest_schedule2: Optional[ScheduleResult] = None
        self._task: Optional[asyncio.Task] = None
        self._last_purge: Optional[date] = None
        # Для добових підсумків: попередній знімок (час + чи була мережа).
        self._prev_ts: Optional[datetime] = None
        self._prev_grid: Optional[bool] = None
        # Діагностичний лог «температура ↔ ліміт заряду» (тротлінг).
        self._ct_log_enabled = bool(getattr(settings, "charge_temp_log_enabled", True))
        self._ct_log_interval = max(
            30, int(getattr(settings, "charge_temp_log_interval_seconds", 180) or 180))
        self._last_ct_log: Optional[datetime] = None

    async def run_once(self) -> None:
        snap: Optional[InverterSnapshot] = None
        try:
            snap = await self.source.fetch()
            self.latest = snap
            self.latest_error = None
            db.add_history(snap)
            try:
                db.roll_daily(snap, self._prev_ts, self._prev_grid)
            except Exception:  # noqa: BLE001 — підсумки не повинні ламати опитування
                log.exception("Помилка оновлення добових підсумків")
            self._prev_ts = snap.ts
            self._prev_grid = bool(snap.grid_present)
            self._maybe_log_charge_temp(snap)
        except Exception as exc:  # noqa: BLE001
            self.latest_error = str(exc)
            log.warning("Помилка опитування джерела (%s): %s", self.source.name, exc)

        try:
            self.latest_schedule = await self.schedule_provider.fetch()
        except Exception as exc:  # noqa: BLE001
            log.warning("Помилка графіка: %s", exc)

        try:
            self.engine.process(snap, self.latest_schedule)
        except Exception as exc:  # noqa: BLE001
            log.exception("Помилка рушія сповіщень: %s", exc)

        # Керування зарядкою EV (ізольовано: збій не ламає опитування).
        if self.charger is not None:
            try:
                await self.charger.process(snap)
            except Exception:  # noqa: BLE001
                log.exception("Помилка контролера зарядки")
            try:
                await self.charger.record_total_if_due()
            except Exception:  # noqa: BLE001
                log.exception("Помилка запису лічильника зарядки")

        # Другий графік + нагадування в окремий канал (повністю ізольовано:
        # будь-який збій тут не впливає на основне опитування й сповіщення).
        if self.schedule2_provider is not None:
            try:
                self.latest_schedule2 = await self.schedule2_provider.fetch()
            except Exception as exc:  # noqa: BLE001
                log.warning("Помилка графіка2: %s", exc)
            if self.reminder2 is not None and self.latest_schedule2 is not None:
                try:
                    self.reminder2.process(self.latest_schedule2)
                except Exception as exc:  # noqa: BLE001
                    log.exception("Помилка нагадувань2: %s", exc)

        # раз на добу чистимо стару історію
        today = datetime.now().date()
        if self._last_purge != today:
            try:
                db.purge_old(days=40)   # вистачає для перегляду «місяць»
            except Exception:  # noqa: BLE001
                pass
            self._last_purge = today

    def _maybe_log_charge_temp(self, snap: InverterSnapshot) -> None:
        """Періодично писати точку «температура ↔ ліміт заряду». Будь-який
        збій тут не повинен впливати на опитування."""
        if not self._ct_log_enabled:
            return
        try:
            now = snap.ts
            if (self._last_ct_log is not None
                    and (now - self._last_ct_log).total_seconds() < self._ct_log_interval):
                return
            if snap.battery_temp is None and snap.bms_charge_current_limit is None:
                return
            self._last_ct_log = now
            db.log_charge_temp(
                now.isoformat(timespec="seconds"),
                snap.battery_temp, snap.bms_charge_current_limit,
                snap.battery_soc, snap.battery_current, snap.battery_power)
        except Exception:  # noqa: BLE001
            log.exception("Помилка логування температури/ліміту заряду")

    async def _loop(self) -> None:
        while True:
            await self.run_once()
            await asyncio.sleep(self.s.poll_interval_seconds)

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="poller")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None
