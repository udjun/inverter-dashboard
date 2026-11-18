"""Постачальник графіка відключень для м. Київ (ДТЕК Київські електромережі / YASNO).

Пряме джерело YASNO/ДТЕК закрите бот-захистом (Incapsula) і з домашньої IP не
віддає дані. Тому беремо статичне дзеркало, яке публікується через GitHub-CDN
(проєкт Baskerville42/outage-data-ua, файл data/kyiv.json) — воно вантажиться
без ключа з будь-якої IP. URL налаштовується в .env (SCHEDULE2_URL).

Формат JSON (kyiv.json):
  {
    "lastUpdated": "2026-11-17T...Z",
    "fact": { "today": <unix_ts>, "update": "16.11.2026 23:46",
              "data": { "<today_ts>": { "GPV54.1": {"1": "yes", ..., "24": "no"}, ... } } },
    "preset": { "data": { "GPV54.1": {"1": {"1": "yes", ...}, ... "7": {...}}, ... } }
  }
  fact   — підтверджений графік на сьогодні (пер-година, пер-група);
  preset — тижневий шаблон (день тижня 1..7 -> година 1..24 -> статус).
Статуси годин: yes|no|maybe|first|second|mfirst|msecond (як і в основному джерелі).
Година з ключем "N" — це проміжок, що починається о (N-1):00.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional
from zoneinfo import ZoneInfo

import httpx

from .base import ScheduleProvider
from ..models import ScheduleDay, ScheduleResult, ScheduleSlot

log = logging.getLogger("schedule.yasno_kyiv_bridge")


class YasnoKyivBridgeProvider(ScheduleProvider):
    name = "yasno_kyiv_bridge"

    def __init__(self, url: str, queue: str, region: str, timezone_name: str,
                 refresh_seconds: int = 900, max_age_hours: int = 24):
        self.url = url
        self.queue = queue
        self.region = region
        self.tz = ZoneInfo(timezone_name)
        self.refresh_seconds = refresh_seconds
        self.max_age_hours = max_age_hours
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

    def _empty(self, updated_at: Optional[str], dtek_updated: Optional[str],
               stale: bool, error: Optional[str]) -> ScheduleResult:
        return ScheduleResult(queue=self.queue, region=self.region, source=self.name,
                              updated_at=updated_at, dtek_updated=dtek_updated,
                              stale=stale, days=[], error=error)

    async def fetch(self) -> ScheduleResult:
        now_m = time.time()
        if self._cache and (now_m - self._cache_ts) < self.refresh_seconds:
            return self._cache
        try:
            resp = await self._client.get(self.url)
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            log.warning("Графік2: помилка завантаження (%s)", exc)
            if self._cache:
                return self._cache
            return self._empty(None, None, True, str(exc))

        updated_at = data.get("lastUpdated")
        fact = data.get("fact") or {}
        preset = (data.get("preset") or {}).get("data") or {}
        dtek_updated = fact.get("update")
        stale = self._is_stale(updated_at)

        grp_week = preset.get(self.queue)
        # Підтверджений графік на сьогодні (fact): fact.data[<today_ts>][<group>]
        today_ts = fact.get("today")
        fact_by_ts = fact.get("data") or {}
        today_fact = {}
        if today_ts is not None:
            today_fact = (fact_by_ts.get(str(today_ts)) or {}).get(self.queue) or {}

        if grp_week is None and not today_fact:
            res = self._empty(updated_at, dtek_updated, stale,
                              f"Група {self.queue} відсутня у джерелі")
            self._cache, self._cache_ts = res, now_m
            return res

        # Дати сьогодні/завтра
        if today_ts is not None:
            today_date = datetime.fromtimestamp(float(today_ts), tz=self.tz).date()
        else:
            today_date = datetime.now(self.tz).date()
        tomorrow_date = today_date + timedelta(days=1)
        today_dow = today_date.isoweekday()
        tomorrow_dow = tomorrow_date.isoweekday()

        week = grp_week or {}
        today_map = today_fact or week.get(str(today_dow), {})
        tomorrow_map = week.get(str(tomorrow_dow), {})

        days = [
            self._build_day(today_date.isoformat(), "Сьогодні", today_map),
            self._build_day(tomorrow_date.isoformat(), "Завтра", tomorrow_map),
        ]
        res = ScheduleResult(queue=self.queue, region=self.region, source=self.name,
                             updated_at=updated_at, dtek_updated=dtek_updated,
                             stale=stale, days=days)
        self._cache, self._cache_ts = res, now_m
        return res

    def _is_stale(self, updated_at: Optional[str]) -> bool:
        if not updated_at:
            return True
        try:
            s = updated_at.replace("Z", "+00:00")
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            age = datetime.now(timezone.utc) - dt.astimezone(timezone.utc)
            return age > timedelta(hours=self.max_age_hours)
        except ValueError:
            return True
