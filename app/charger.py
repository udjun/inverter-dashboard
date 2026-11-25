"""Контролер зарядки електромобіля (OnCharger) по локальній мережі.

Призначення: коли міська мережа зникає (дім переходить на акумулятори) —
заблокувати зарядку авто, щоб вона не розряджала батареї інвертора; коли
світло повертається — розблокувати. Повністю локально, через той самий
HTTP-API, що й вебпанель зарядки:

    стан:  GET http://<host>/status  -> {"loc":0|1, "amp1":.., "state":..}
    стоп:  GET http://<host>/api?param=lock&value=1
    старт: GET http://<host>/api?param=lock&value=0

Логіка «за станом» (а не лише за моментом перемикання): якщо авто підключили
вже під час відключення, зарядка все одно буде заблокована, бо на кожному
опитуванні ми звіряємо бажаний стан із фактичним. Факт «ми заблокували через
відключення» зберігається в kv (SQLite), тож перезапуск сервісу під час
відключення не призводить до «залипання» блокування після повернення світла.

Будь-які збої (зарядка офлайн, таймаут) лише логуються й НЕ впливають на
опитування інвертора та сповіщення.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

import httpx

from .config import Settings
from .models import InverterSnapshot
from .telegram.bot import Notifier

log = logging.getLogger("charger")

_KV_LOCKED_BY_US = "charger_locked_by_us"
# Чи заблокували ми АКТИВНУ сесію зарядки (щоб при поверненні світла надіслати
# «відновлено» лише в цьому випадку). Persist, щоб переживати рестарт сервісу.
_KV_SESSION_INTERRUPTED = "charger_session_interrupted"

# Тексти сповіщень (узгоджено з користувачем). Шлемо ЛИШЕ коли авто реально
# заряджалось: зупинили активну зарядку -> STOP; відновили її -> START.
# Якщо під час відключення зарядки не було, станцію блокуємо/розблоковуємо
# мовчки (без сповіщень про стан станції).
STOP_MSG = ("⛔ <b>Зарядку авто зупинено</b>\n"
            "Дім перейшов на акумулятори.")
START_MSG = ("🟢🚗 <b>Зарядку авто відновлено</b>\n"
             "Повернулась мережа.")
# Авто підключили під час відключення (сесії не було) — після повернення
# світла станція розблокувалась і зарядка реально почалась.
BEGIN_MSG = ("🟢🚗 <b>Зарядку авто розпочато</b>\n"
             "Повернулась мережа.")


class ChargerController:
    def __init__(self, settings: Settings, notifier: Optional[Notifier] = None):
        self.s = settings
        self.notifier = notifier
        self.tz = ZoneInfo(settings.timezone)
        self.host = (settings.charger_host or "").strip()
        self.enabled = bool(settings.charger_control_enabled and self.host)
        self.timeout = float(settings.charger_timeout_seconds or 5)
        self.confirm = max(1, int(settings.charger_confirm_polls or 2))
        self.resume_delay = timedelta(
            seconds=max(0, int(settings.charger_resume_delay_seconds or 0)))
        self.record_interval = max(60, int(
            getattr(settings, "charger_record_interval_seconds", 300) or 300))
        self._client: Optional[httpx.AsyncClient] = None
        # Чи саме ми заблокували зарядку через відключення (persist у kv).
        self._locked_by_us = self._load_locked_flag()
        # Чи заблокували ми активну сесію зарядки (persist у kv).
        self._session_interrupted = self._load_bool(_KV_SESSION_INTERRUPTED)
        self.start_watch_seconds = max(0, int(
            getattr(settings, "charger_start_watch_seconds", 180) or 0))
        self._absent_count = 0                       # підтвердження відсутності мережі
        self._grid_back_ts: Optional[datetime] = None  # коли мережа повернулась
        self._last_record_ts: Optional[datetime] = None  # коли востаннє писали лічильник
        # До цього часу стежимо, чи почалась зарядка після розблокування
        # (авто могли підключити під час відключення). None — не стежимо.
        self._start_watch_until: Optional[datetime] = None

    # ---- службове ----
    def _now(self) -> datetime:
        return datetime.now(self.tz)

    def _load_locked_flag(self) -> bool:
        try:
            from . import db
            return bool(db.kv_get(_KV_LOCKED_BY_US, False))
        except Exception:  # noqa: BLE001
            return False

    def _save_locked_flag(self, value: bool) -> None:
        self._locked_by_us = value
        try:
            from . import db
            db.kv_set(_KV_LOCKED_BY_US, bool(value))
        except Exception:  # noqa: BLE001
            log.exception("Зарядка: не вдалося зберегти стан блокування")

    def _load_bool(self, key: str) -> bool:
        try:
            from . import db
            return bool(db.kv_get(key, False))
        except Exception:  # noqa: BLE001
            return False

    def _save_session_interrupted(self, value: bool) -> None:
        self._session_interrupted = value
        try:
            from . import db
            db.kv_set(_KV_SESSION_INTERRUPTED, bool(value))
        except Exception:  # noqa: BLE001
            log.exception("Зарядка: не вдалося зберегти стан сесії")

    @staticmethod
    def _is_charging(d: dict) -> bool:
        """Чи реально йде зарядка зараз (за статусом станції)."""
        try:
            state = int(d.get("state") or 0)
        except (TypeError, ValueError):
            state = 0
        try:
            amp_ma = float(d.get("amp1") or 0)
        except (TypeError, ValueError):
            amp_ma = 0.0
        return state == 3 or amp_ma >= 200.0   # >=0.2 A вважаємо активною зарядкою

    def _base(self) -> str:
        h = self.host
        if not h.startswith("http"):
            h = "http://" + h
        return h.rstrip("/")

    def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(self.timeout))
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            client, self._client = self._client, None
            try:
                await client.aclose()
            except Exception:  # noqa: BLE001
                pass

    # ---- HTTP до зарядки ----
    async def fetch_status(self) -> Optional[dict]:
        """Сирий /status зарядки (dict) або None, якщо недоступна."""
        try:
            r = await self._ensure_client().get(self._base() + "/status")
            r.raise_for_status()
            return r.json()
        except Exception as exc:  # noqa: BLE001
            log.warning("Зарядка недоступна (/status): %s", exc)
            return None

    async def _get_lock_state(self) -> Optional[int]:
        """Повертає loc (0/1) або None, якщо зарядка недоступна."""
        d = await self.fetch_status()
        if not d:
            return None
        loc = d.get("loc")
        return None if loc is None else int(loc)

    @property
    def locked_by_us(self) -> bool:
        return bool(self._locked_by_us)

    async def _set_lock(self, value: int) -> bool:
        try:
            r = await self._ensure_client().get(
                self._base() + "/api", params={"param": "lock", "value": int(value)})
            r.raise_for_status()
            log.info("Зарядка: надіслано lock=%s", value)
            return True
        except Exception as exc:  # noqa: BLE001
            log.warning("Зарядка: не вдалося надіслати lock=%s: %s", value, exc)
            return False

    async def record_total_if_due(self) -> None:
        """Раз на record_interval фіксувати лічильник «передано всього» у БД
        (для місячної статистики споживання авто). Збої лише логуються."""
        if not self.enabled:
            return
        now = self._now()
        if (self._last_record_ts is not None
                and (now - self._last_record_ts).total_seconds() < self.record_interval):
            return
        d = await self.fetch_status()
        if not d:
            return
        wat = d.get("wat")
        if wat is None:
            return
        try:
            total_kwh = round(float(wat) / 1000.0, 3)
        except (TypeError, ValueError):
            return
        self._last_record_ts = now
        try:
            from . import db
            db.roll_charger_total(now.date().isoformat(), total_kwh)
        except Exception:  # noqa: BLE001
            log.exception("Зарядка: не вдалося зберегти лічильник")

    def _notify(self, text: str) -> None:
        if self.notifier is None:
            return
        try:
            self.notifier.enqueue(text)
        except Exception:  # noqa: BLE001
            log.exception("Зарядка: помилка сповіщення")

    # ---- головний виклик (раз на опитування) ----
    async def process(self, snap: Optional[InverterSnapshot]) -> None:
        if not self.enabled:
            return
        # Без надійних даних про мережу нічого не чіпаємо.
        if snap is None or not getattr(snap, "online", False):
            return
        if snap.grid_present is None:
            return
        if bool(snap.grid_present):
            await self._on_grid_present()
        else:
            await self._on_grid_absent()

    async def _on_grid_absent(self) -> None:
        self._grid_back_ts = None
        self._start_watch_until = None   # світло знову зникло — не стежимо за стартом
        self._absent_count += 1
        if self._absent_count < self.confirm:
            return
        d = await self.fetch_status()
        if not d or d.get("loc") is None:
            return  # зарядка офлайн — спробуємо наступного циклу
        loc = int(d.get("loc"))
        if loc == 1:
            # Вже заблоковано. Якщо це зробили ми раніше (і втратили прапорець
            # після рестарту) — підхопимо, щоб коректно розблокувати потім.
            if not self._locked_by_us:
                self._save_locked_flag(True)
            return
        # loc == 0 — зарядка дозволена під час відключення: блокуємо.
        charging = self._is_charging(d)
        if await self._set_lock(1):
            newly = not self._locked_by_us
            self._save_locked_flag(True)
            if newly:
                # Сповіщаємо лише якщо реально обірвали активну зарядку.
                if charging:
                    self._save_session_interrupted(True)
                    self._notify(STOP_MSG)
                else:
                    self._save_session_interrupted(False)

    async def _on_grid_present(self) -> None:
        self._absent_count = 0
        # Спостереження «чи почалась зарядка» після розблокування — незалежно
        # від стану блокування (на цей момент станцію вже розблоковано).
        if self._start_watch_until is not None:
            await self._check_charging_started()
        if not self._locked_by_us:
            self._grid_back_ts = None
            return
        now = self._now()
        if self._grid_back_ts is None:
            self._grid_back_ts = now
            return
        if now - self._grid_back_ts < self.resume_delay:
            return
        loc = await self._get_lock_state()
        if loc is None:
            return  # зарядка офлайн — спробуємо наступного циклу
        if loc == 1 and not await self._set_lock(0):
            return  # не вдалось — повторимо наступного циклу
        self._save_locked_flag(False)
        self._grid_back_ts = None
        if self._session_interrupted:
            # Була перервана активна зарядка — одразу «відновлено».
            self._notify(START_MSG)
            self._start_watch_until = None
        elif self.start_watch_seconds > 0:
            # Сесії не було, але авто могли підключити під час відключення —
            # постежимо, чи реально почнеться зарядка після розблокування.
            self._start_watch_until = self._now() + timedelta(
                seconds=self.start_watch_seconds)
        self._save_session_interrupted(False)

    async def _check_charging_started(self) -> None:
        """Після розблокування стежимо, чи почалась зарядка, і якщо так —
        шлемо «розпочато» (для авто, підключеного під час відключення)."""
        if self._start_watch_until is None:
            return
        if self._now() >= self._start_watch_until:
            self._start_watch_until = None    # вікно вийшло — тиша
            return
        d = await self.fetch_status()
        if not d:
            return
        if self._is_charging(d):
            self._start_watch_until = None
            self._notify(BEGIN_MSG)
