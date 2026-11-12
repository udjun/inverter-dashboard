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
                 telegram: Optional[TelegramBot] = None):
        self.s = settings
        self.source = source
        self.schedule_provider = schedule_provider
        self.engine = engine
        self.telegram = telegram
        self.latest: Optional[InverterSnapshot] = None
        self.latest_error: Optional[str] = None
        self.latest_schedule: Optional[ScheduleResult] = None
        self._task: Optional[asyncio.Task] = None
        self._last_purge: Optional[date] = None

    async def run_once(self) -> None:
        snap: Optional[InverterSnapshot] = None
        try:
            snap = await self.source.fetch()
            self.latest = snap
            self.latest_error = None
            db.add_history(snap)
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

        # раз на добу чистимо стару історію
        today = datetime.now().date()
        if self._last_purge != today:
            try:
                db.purge_old(days=40)   # вистачає для перегляду «місяць»
            except Exception:  # noqa: BLE001
                pass
            self._last_purge = today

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
