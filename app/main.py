"""FastAPI-застосунок: дашборд + JSON API + фоновий поллер + Telegram-бот."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from zoneinfo import ZoneInfo

import base64
import ipaddress
import secrets

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import db
from .config import get_settings
from .formatters import (battery_runtime_hours, schedule_text, status_text,
                         usable_energy_kwh)
from .notify_engine import NotifyEngine, OutageReminder
from .polling import Poller
from .schedule.factory import build_schedule_provider, build_schedule2_provider
from .sources.factory import build_source
from .telegram.bot import TelegramBot

LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
LOG_DIR.mkdir(exist_ok=True)
_handlers = [logging.StreamHandler()]
try:
    from datetime import date
    _fh = logging.FileHandler(LOG_DIR / f"service-{date.today().isoformat()}.log",
                              encoding="utf-8")
    _handlers.append(_fh)
except Exception:  # noqa: BLE001
    pass
logging.basicConfig(
    level=getattr(logging, get_settings().log_level.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    handlers=_handlers,
)
log = logging.getLogger("main")

STATIC_DIR = Path(__file__).resolve().parent / "static"

# Без кешування: браузер щоразу перевіряє свіжість файлів (304, якщо не
# змінилися). Інакше мобільні браузери підхоплюють старий app.js/CSS і
# дашборд ламається після оновлення.
_NO_CACHE = "no-cache, must-revalidate"


class NoCacheStaticFiles(StaticFiles):
    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        resp.headers["Cache-Control"] = _NO_CACHE
        return resp


class AppState:
    poller: Poller
    engine: NotifyEngine
    telegram: TelegramBot


state = AppState()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    db.init_db()
    log.info("Джерело даних: %s | Графік: %s (черга %s)",
             settings.data_source, settings.schedule_provider, settings.schedule_queue)

    source = build_source(settings)
    schedule_provider = build_schedule_provider(settings)

    telegram = TelegramBot(settings)
    engine = NotifyEngine(settings, telegram, event_sink=db.log_event)

    # Другий графік (інша адреса) + окремий бот/канал: лише нагадування
    # «за N хв до відключення». Вмикається, лише коли задано токен і чат.
    schedule2_provider = None
    reminder2 = None
    telegram2 = None
    if settings.schedule2_enabled and settings.schedule2_telegram_bot_token \
            and settings.schedule2_telegram_chat_ids:
        schedule2_provider = build_schedule2_provider(settings)
        telegram2 = TelegramBot(
            settings,
            token=settings.schedule2_telegram_bot_token,
            chat_ids=settings.schedule2_telegram_chat_ids,
            enabled=True,
            commands_enabled=False,
        )
        reminder2 = OutageReminder(
            notifier=telegram2,
            reminder_minutes=settings.schedule2_reminder_minutes,
            timezone_name=settings.timezone,
            label=settings.schedule2_label,
            queue=settings.schedule2_queue,
            key_prefix="reminder2",
        )
        log.info("Другий графік увімкнено: %s (черга %s), нагадування за %s хв",
                 settings.schedule2_provider, settings.schedule2_queue,
                 settings.schedule2_reminder_minutes)
    elif settings.schedule2_enabled:
        log.info("SCHEDULE2_ENABLED=true, але не задано токен/чат другого бота — "
                 "другий канал вимкнено.")

    # Контролер зарядки EV: блокує зарядку, поки дім на акумуляторах.
    charger = None
    if settings.charger_control_enabled and settings.charger_host:
        from .charger import ChargerController
        charger = ChargerController(settings, telegram)
        log.info("Керування зарядкою увімкнено: %s", settings.charger_host)

    poller = Poller(settings, source, schedule_provider, engine, telegram,
                    schedule2_provider=schedule2_provider, reminder2=reminder2,
                    charger=charger)

    # Команди бота використовують актуальні дані поллера.
    async def status_cb() -> str:
        return status_text(settings, poller.latest, engine)

    async def schedule_cb() -> str:
        return schedule_text(poller.latest_schedule)

    async def mute_cb(minutes: int) -> str:
        return engine.set_mute(minutes)

    telegram.status_cb = status_cb
    telegram.schedule_cb = schedule_cb
    telegram.mute_cb = mute_cb

    state.poller = poller
    state.engine = engine
    state.telegram = telegram

    await telegram.start()
    if telegram2 is not None:
        await telegram2.start()
    await poller.run_once()     # перше опитування одразу, щоб дашборд не був порожнім
    poller.start()
    log.info("Готово. Дашборд: http://localhost:%s", settings.port)
    try:
        yield
    finally:
        await poller.stop()
        await telegram.stop()
        if telegram2 is not None:
            await telegram2.stop()
        await source.aclose()
        await schedule_provider.aclose()
        if schedule2_provider is not None:
            await schedule2_provider.aclose()


app = FastAPI(title="Deye Inverter Dashboard", lifespan=lifespan)


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    """HTTP Basic-автентифікація для всіх маршрутів (окрім /api/health),
    якщо AUTH_ENABLED=true та задано пароль."""
    s = get_settings()
    if not s.auth_enabled or not s.auth_password or request.url.path == "/api/health":
        return await call_next(request)
    ok = False
    hdr = request.headers.get("Authorization", "")
    if hdr.startswith("Basic "):
        try:
            user, _, pwd = base64.b64decode(hdr[6:]).decode("utf-8").partition(":")
            ok = (secrets.compare_digest(user, s.auth_username)
                  and secrets.compare_digest(pwd, s.auth_password))
        except Exception:  # noqa: BLE001
            ok = False
    if not ok:
        return Response(status_code=401,
                        headers={"WWW-Authenticate": 'Basic realm="Inverter Dashboard"'})
    return await call_next(request)


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html",
                        headers={"Cache-Control": _NO_CACHE})


@app.get("/api/state")
async def api_state():
    s = get_settings()
    snap = state.poller.latest
    online = snap is not None and snap.online and state.poller.latest_error is None
    from datetime import datetime
    now = datetime.now(ZoneInfo(s.timezone))
    data = {
        "source": s.data_source,
        "online": online,
        "error": state.poller.latest_error,
        "poll_interval": s.poll_interval_seconds,
        "telegram_enabled": state.telegram.enabled,
        "address": s.site_address,
        "server_time": now.isoformat(),
        "battery_min_soc": s.battery_min_soc,
        "rated_power": (snap.rated_power if snap and snap.rated_power
                        else s.inverter_rated_power_w),
        "light": {
            "present": bool(snap.grid_present) if snap else None,
            "duration": state.engine.get_light_duration(),
            "voltage": snap.grid_voltage if snap else None,
        },
        "snapshot": snap.to_dict() if snap else None,
        "battery_runtime_h": battery_runtime_hours(snap, s.battery_min_soc) if snap else None,
        "usable_energy_kwh": usable_energy_kwh(snap, s.battery_min_soc) if snap else None,
    }
    return JSONResponse(data)


@app.get("/api/schedule")
async def api_schedule():
    sched = state.poller.latest_schedule
    return JSONResponse(sched.to_dict() if sched else {"days": [], "error": "немає даних"})


@app.get("/api/history")
async def api_history(hours: int = 24):
    return JSONResponse({"rows": db.get_history(hours=hours)})


@app.get("/api/events")
async def api_events(limit: int = 50):
    """Лог подій (сповіщень): коли і про що спрацював алерт."""
    return JSONResponse({"rows": db.get_events(limit=limit)})


@app.get("/api/daily")
async def api_daily(days: int = 0):
    """Добові підсумки (вічні). days=0 — усі наявні; інакше за N останніх діб."""
    rows = db.get_daily_summary(days=None if days <= 0 else days)
    total_hours = round(sum(r.get("hours_on_battery") or 0 for r in rows), 1)
    return JSONResponse({"rows": rows, "total_hours_on_battery": total_hours})


@app.get("/api/charger")
async def api_charger():
    """Стан зарядки EV (для картки на дашборді)."""
    s = get_settings()
    ctrl = getattr(state.poller, "charger", None) if state.poller else None
    if not (s.charger_control_enabled and s.charger_host) or ctrl is None:
        return JSONResponse({"enabled": False})
    d = await ctrl.fetch_status()
    if not d:
        return JSONResponse({"enabled": True, "online": False,
                             "locked_by_us": ctrl.locked_by_us})
    loc = int(d.get("loc") or 0)
    amp = round(float(d.get("amp1") or 0) / 1000.0, 1)   # amp1 у мА -> А
    volt = round(float(d.get("volt") or 0) / 10.0, 1)    # volt у 0.1 В -> В
    power_kw = round(amp * volt / 1000.0, 2) if amp > 0 else 0.0
    if loc == 1:
        status = "locked"
    elif amp > 0:
        status = "charging"
    else:
        status = "idle"
    return JSONResponse({
        "enabled": True, "online": True,
        "lock": loc, "locked_by_us": ctrl.locked_by_us, "status": status,
        "current_a": amp, "voltage_v": volt, "power_kw": power_kw,
        "total_kwh": round(float(d.get("wat") or 0) / 1000.0, 2),
        "session_wh": int(d.get("wsec") or 0),
        "elapsed_s": int(d.get("elapsed") or 0),
        "temp_c": round(float(d.get("temp1") or 0) / 10.0, 1),
        "host": s.charger_host,
    })


@app.get("/api/charger-monthly")
async def api_charger_monthly():
    """Місячне споживання авто (кВт·г) з накопичувального лічильника зарядки."""
    s = get_settings()
    if not (s.charger_control_enabled and s.charger_host):
        return JSONResponse({"enabled": False, "months": []})
    return JSONResponse({"enabled": True, "months": db.get_charger_monthly()})


@app.get("/api/charge-temp")
async def api_charge_temp(hours: int = 0):
    """Діагностика: крива «температура батареї ↔ макс. ліміт струму заряду».
    hours>0 — додати сирий лог за N останніх годин."""
    curve = db.get_charge_temp_curve()
    out = {"curve": curve, "points": sum(c.get("samples", 0) for c in curve)}
    if hours > 0:
        out["log"] = db.get_charge_temp_log(hours=hours)
    return JSONResponse(out)


def _is_local(host: str) -> bool:
    if host in ("localhost", ""):
        return host == "localhost"
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback or ip.is_private
    except ValueError:
        return False


@app.post("/api/test-notification")
async def api_test_notification(request: Request):
    # Дія доступна лише з локальної мережі (не з інтернету).
    host = request.client.host if request.client else ""
    if not _is_local(host):
        return JSONResponse(
            {"ok": False, "message": "Доступно лише з локальної мережі."}, status_code=403)
    from datetime import datetime
    txt = ("🔔 <b>Тестове повідомлення</b>\n"
           f"Дашборд інвертора працює. {datetime.now().strftime('%H:%M:%S')}")
    ok = await state.telegram.send_now(txt)
    if not state.telegram.enabled:
        return JSONResponse(
            {"ok": False, "enabled": False,
             "message": "Telegram вимкнено. Увімкніть TELEGRAM_ENABLED=true у .env "
                        "і задайте TELEGRAM_BOT_TOKEN та TELEGRAM_CHAT_ID."})
    return JSONResponse(
        {"ok": ok, "enabled": True,
         "message": "Надіслано ✅" if ok else "Не вдалося надіслати (див. логи)."})


@app.get("/api/health")
async def api_health():
    s = get_settings()
    return {"status": "ok", "source": s.data_source,
            "telegram_enabled": state.telegram.enabled}


app.mount("/static", NoCacheStaticFiles(directory=STATIC_DIR), name="static")
