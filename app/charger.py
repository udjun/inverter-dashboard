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

import asyncio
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
# Розблокували після перерваної сесії, але авто так і не почало заряджатись
# (навіть після «нуджів») — потрібне ручне втручання.
FAIL_MSG = ("⚠️ <b>Зарядка авто не відновилась</b>\n"
            "Мережа повернулась і напруга в нормі, але авто не почало "
            "заряджатись. Відкрийте застосунок Tesla і натисніть "
            "«Почати зарядку».")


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
        # --- Розумне відновлення ---
        self.smart_resume = bool(getattr(settings, "charger_smart_resume_enabled", True))
        self.resume_min_voltage = float(getattr(settings, "charger_resume_min_voltage", 215.0) or 0)
        self.resume_volt_stable_s = max(0, int(
            getattr(settings, "charger_resume_voltage_stable_seconds", 60) or 0))
        self.resume_max_wait_s = max(0, int(
            getattr(settings, "charger_resume_max_wait_seconds", 900) or 0))
        self.resume_confirm_s = max(0, int(
            getattr(settings, "charger_resume_confirm_seconds", 120) or 0))
        self.resume_nudge_interval_s = max(30, int(
            getattr(settings, "charger_resume_nudge_interval_seconds", 180) or 180))
        self.resume_deadline_s = max(0, int(
            getattr(settings, "charger_resume_deadline_seconds", 1200) or 0))
        self._absent_count = 0                       # підтвердження відсутності мережі
        self._grid_back_ts: Optional[datetime] = None  # коли мережа повернулась
        self._last_record_ts: Optional[datetime] = None  # коли востаннє писали лічильник
        # Відколи напруга безперервно >= resume_min_voltage (None — зараз нижче).
        self._volt_ok_since: Optional[datetime] = None
        # Вікно перевірки «чи поїхала зарядка» після розблокування (None — не стежимо).
        self._resume_until: Optional[datetime] = None
        self._resume_interrupted = False     # чи була перервана активна сесія
        self._resume_started_ts: Optional[datetime] = None  # коли розблокували
        self._last_nudge_ts: Optional[datetime] = None      # коли востаннє «штовхали»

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
        have_grid = (snap is not None and getattr(snap, "online", False)
                     and snap.grid_present is not None)
        if have_grid:
            if bool(snap.grid_present):
                await self._on_grid_present(snap)
            else:
                await self._on_grid_absent()
            return
        # Немає надійного знімка інвертора (deye_local завмер/блимає). Якщо ми
        # вже в процесі відновлення після повернення світла — НЕ замерзаємо:
        # ведемо його по /status самої станції (там є і напруга, і факт
        # зарядки), щоб нуджі та алерт спрацьовували навіть коли джерело
        # інвертора недоступне. Блокування/розблокування ж (до входу в
        # resume-watch) усе одно потребує надійних даних про мережу.
        if self._resume_until is not None:
            await self._resume_watch(None, self._now())

    def _reset_resume(self) -> None:
        """Скинути стан перевірки відновлення зарядки."""
        self._resume_until = None
        self._resume_interrupted = False
        self._resume_started_ts = None
        self._last_nudge_ts = None

    async def _on_grid_absent(self) -> None:
        self._grid_back_ts = None
        self._volt_ok_since = None
        self._reset_resume()             # світло знову зникло — не стежимо за стартом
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

    def _track_voltage(self, snap: InverterSnapshot, now: datetime) -> None:
        """Відстежує, відколи напруга безперервно >= resume_min_voltage."""
        v = snap.grid_voltage
        if v is not None and v >= self.resume_min_voltage:
            if self._volt_ok_since is None:
                self._volt_ok_since = now
        else:
            self._volt_ok_since = None

    @staticmethod
    def _volt_from_status(d: Optional[dict]) -> Optional[float]:
        """Напруга мережі з /status зарядки. Станція віддає децивольти
        (напр. 2208 -> 220.8 В). Якщо мережі нема — станція без живлення:
        або не відповідає, або повертає ~0."""
        if not d:
            return None
        try:
            v = float(d.get("volt"))
        except (TypeError, ValueError):
            return None
        if v <= 0:
            return None
        return v / 10.0 if v > 400 else v

    def _voltage_firm(self, snap: Optional[InverterSnapshot], now: datetime,
                      d: Optional[dict] = None) -> bool:
        """Напруга зараз у нормі (миттєво). Якщо знімка інвертора нема —
        беремо напругу з /status самої станції."""
        v = snap.grid_voltage if snap is not None else None
        if v is None:
            v = self._volt_from_status(d)
        return v is not None and v >= self.resume_min_voltage

    def _voltage_stable(self, now: datetime) -> bool:
        """Напруга тримається >= min уже resume_volt_stable_s секунд."""
        return (self._volt_ok_since is not None
                and (now - self._volt_ok_since).total_seconds() >= self.resume_volt_stable_s)

    async def _on_grid_present(self, snap: InverterSnapshot) -> None:
        self._absent_count = 0
        now = self._now()
        self._track_voltage(snap, now)

        # Уже розблокували — стежимо, чи реально поїхала зарядка.
        if self._resume_until is not None:
            await self._resume_watch(snap, now)
            return

        if not self._locked_by_us:
            self._grid_back_ts = None
            return

        if self._grid_back_ts is None:
            self._grid_back_ts = now
            return
        elapsed = (now - self._grid_back_ts).total_seconds()
        if elapsed < self.resume_delay.total_seconds():
            return
        # Розумний гейт: чекаємо, доки напруга підніметься і ТРИМАЄТЬСЯ, але не
        # довше за стелю (щоб не зависнути назавжди на кволій мережі).
        if self.smart_resume and not self._voltage_stable(now) \
                and elapsed < self.resume_max_wait_s:
            return

        loc = await self._get_lock_state()
        if loc is None:
            return  # зарядка офлайн — спробуємо наступного циклу
        if loc == 1 and not await self._set_lock(0):
            return  # не вдалось — повторимо наступного циклу
        self._save_locked_flag(False)
        self._grid_back_ts = None

        interrupted = self._session_interrupted
        self._save_session_interrupted(False)

        if not self.smart_resume:
            # Старе поведінка: перервану сесію одразу «відновлено»; інакше
            # коротке вікно на BEGIN без нуджів/алертів.
            if interrupted:
                self._notify(START_MSG)
            elif self.start_watch_seconds > 0:
                self._resume_interrupted = False
                self._resume_started_ts = now
                self._last_nudge_ts = None
                self._resume_until = now + timedelta(seconds=self.start_watch_seconds)
            return

        # Розумне відновлення: НЕ рапортуємо одразу — спершу переконаємось,
        # що зарядка реально пішла (і за потреби «штовхнемо»).
        self._resume_interrupted = interrupted
        self._resume_started_ts = now
        self._last_nudge_ts = None
        dl = self.resume_deadline_s if interrupted else self.start_watch_seconds
        self._resume_until = (now + timedelta(seconds=dl)) if dl > 0 else None
        if self._resume_until is None:
            # Нема за чим стежити (не було сесії і вікно 0) — тиша.
            self._reset_resume()

    async def _nudge(self) -> None:
        """Делікатно «штовхнути» авто до повторного старту: lock=1 -> пауза ->
        lock=0 (станція на мить забирає живлення, і Tesla ре-ініціює сесію)."""
        log.info("Зарядка: нудж (lock=1->lock=0) для повторного старту сесії")
        if await self._set_lock(1):
            await asyncio.sleep(3)
            await self._set_lock(0)

    async def _resume_watch(self, snap: Optional[InverterSnapshot], now: datetime) -> None:
        """Після розблокування перевіряє, чи поїхала зарядка. Якщо так — шле
        відповідне сповіщення. Якщо ні: для перерваної сесії періодично штовхає
        (лише коли напруга в нормі), а по дедлайну шле алерт. Для «спекулятивного»
        BEGIN-вікна — лише тихо чекає й шле BEGIN, якщо почалось."""
        if self._resume_until is None:
            return
        d = await self.fetch_status()
        charging = bool(d) and self._is_charging(d)
        if charging:
            self._notify(START_MSG if self._resume_interrupted else BEGIN_MSG)
            self._reset_resume()
            return

        if now >= self._resume_until:
            # FAIL шлемо лише якщо справді БАЧИМО мережу (станція відповідає або
            # є знімок зі світлом). Якщо підтвердити мережу не можемо (джерело
            # завмерло І станція недоступна) — не рапортуємо хибно: тримаємо
            # вікно до наступного разу, коли мережу стане видно.
            grid_seen = (snap is not None and bool(getattr(snap, "grid_present", False))) \
                or bool(d)
            if not grid_seen:
                return
            if self._resume_interrupted:
                self._notify(FAIL_MSG)      # перервану сесію так і не вдалось підняти
            self._reset_resume()
            return

        # Нудж — лише для перерваної сесії, коли станція доступна й напруга тверда.
        if not (self._resume_interrupted and self.smart_resume and d):
            return
        if not self._voltage_firm(snap, now, d):
            return
        since_start = (now - self._resume_started_ts).total_seconds() \
            if self._resume_started_ts else 0
        if since_start < self.resume_confirm_s:
            return  # даємо авто шанс стартувати само перед першим нуджем
        since_nudge = (now - self._last_nudge_ts).total_seconds() \
            if self._last_nudge_ts else None
        if since_nudge is None or since_nudge >= self.resume_nudge_interval_s:
            await self._nudge()
            self._last_nudge_ts = now
