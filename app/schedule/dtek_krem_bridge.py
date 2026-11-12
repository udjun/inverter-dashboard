"""Постачальник графіка відключень для Київської області (ДТЕК КРЕМ).

Джерело: статичний JSON, який формує GitHub Actions-скрейпер dtek-krem-bridge
(обходить бот-захист сайту ДТЕК з IP GitHub і публікує розібраний графік через
CDN GitHub). Це робить джерело доступним із домашнього IP без ключа.
URL налаштовується в .env (SCHEDULE_URL), тож джерело легко замінити.

Формат JSON:
  {
    "updated_at": "...", "dtek_updated": "11.11.2026 20:22",
    "today_date": "YYYY-MM-DD", "tomorrow_date": "YYYY-MM-DD",
    "time_type": {"yes": "...", "no": "...", ...},
    "groups": { "2.2": {"name": "...", "fact_today": {"1": "yes", ...},
                        "week": {"1": {"1": "maybe", ...}, ... "7": {...}}} }
  }
Статуси годин: yes|no|maybe|first|second|mfirst|msecond.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from typing import Dict, Optional
from zoneinfo import ZoneInfo

import httpx

from .base import ScheduleProvider
from ..config import Settings
from ..models import ScheduleDay, ScheduleResult, ScheduleSlot

log = logging.getLogger("schedule.dtek_krem_bridge")


class DtekKremBridgeProvider(ScheduleProvider):
    name = "dtek_krem_bridge"

    def __init__(self, settings: Settings):
        self.s = settings
        self.tz = ZoneInfo(settings.timezone)
        self.url = settings.schedule_url
        self.queue = settings.schedule_queue
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(25.0),
            headers={"User-Agent": "inverter-dashboard/1.0 (+local)"},
            follow_redirects=True,
        )
        self._cache: Optional[ScheduleResult] = None
        self._cache_ts: float = 0.0

    async def aclose(self) -> None:
        await self._client.aclose()

    def _build_day(self, date_str: str, label: str, day_map: Dict[str, str]) -> ScheduleDay:
        slots = []
        for h in range(1, 25):
            status = str(day_map.get(str(h), "yes"))
            start = f"{(h - 1) % 24:02d}:00"
            end = f"{h % 24:02d}:00"
            slots.append(ScheduleSlot(hour=h - 1, status=status, start=start, end=end))
        return ScheduleDay(date=date_str, label=label, slots=slots)

    async def fetch(self) -> ScheduleResult:
        # Кеш, щоб не смикати джерело частіше, ніж SCHEDULE_REFRESH_SECONDS.
        now = time.time()
        if self._cache and (now - self._cache_ts) < self.s.schedule_refresh_seconds:
            return self._cache
        try:
            resp = await self._client.get(self.url)
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            log.warning("Графік: помилка завантаження (%s)", exc)
            if self._cache:
                return self._cache
            return ScheduleResult(queue=self.queue, region=self.s.schedule_region,
                                  source=self.name, updated_at=None, dtek_updated=None,
                                  stale=True, days=[], error=str(exc))

        groups = data.get("groups") or {}
        grp = groups.get(self.queue)
        updated_at = data.get("updated_at")
        dtek_updated = data.get("dtek_updated")

        stale = self._is_stale(updated_at)

        if not grp:
            res = ScheduleResult(queue=self.queue, region=self.s.schedule_region,
                                 source=self.name, updated_at=updated_at,
                                 dtek_updated=dtek_updated, stale=stale, days=[],
                                 error=f"Черга {self.queue} відсутня у джерелі")
            self._cache, self._cache_ts = res, now
            return res

        today_date = data.get("today_date") or datetime.now(self.tz).date().isoformat()
        tomorrow_date = data.get("tomorrow_date") or (
            datetime.now(self.tz).date() + timedelta(days=1)).isoformat()

        week = grp.get("week") or {}
        fact_today = grp.get("fact_today") or {}

        today_dow = datetime.fromisoformat(today_date).isoweekday()
        tomorrow_dow = datetime.fromisoformat(tomorrow_date).isoweekday()

        today_map = fact_today or week.get(str(today_dow), {})
        tomorrow_map = week.get(str(tomorrow_dow), {})

        days = [
            self._build_day(today_date, "Сьогодні", today_map),
            self._build_day(tomorrow_date, "Завтра", tomorrow_map),
        ]
        res = ScheduleResult(queue=self.queue, region=self.s.schedule_region,
                             source=self.name, updated_at=updated_at,
                             dtek_updated=dtek_updated, stale=stale, days=days)
        self._cache, self._cache_ts = res, now
        return res

    def _is_stale(self, updated_at: Optional[str]) -> bool:
        if not updated_at:
            return True
        try:
            dt = datetime.fromisoformat(updated_at)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=self.tz)
            age = datetime.now(self.tz) - dt
            return age > timedelta(hours=self.s.schedule_max_age_hours)
        except ValueError:
            return True
