"""Telegram: надсилання сповіщень (з чергою й повторами) та обробка команд.

Безпека:
  - повідомлення надсилаються ЛИШЕ в TELEGRAM_CHAT_ID із .env;
  - команди приймаються лише від цього chat_id, інші — ігноруються;
  - помилки Telegram (немає мережі, ліміти) логуються й повторюються з
    затримкою та НЕ зупиняють опитування інвертора.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable, List, Optional

import httpx

from ..config import Settings

log = logging.getLogger("telegram")

StrCallback = Callable[[], Awaitable[str]]
MuteCallback = Callable[[int], Awaitable[str]]


class Notifier:
    """Мінімальний інтерфейс, який потрібен рушію сповіщень."""

    def enqueue(self, text: str) -> None:  # pragma: no cover - інтерфейс
        raise NotImplementedError


class StubNotifier(Notifier):
    """Заглушка для тестів: нічого не надсилає, лише збирає повідомлення."""

    def __init__(self) -> None:
        self.messages: List[str] = []

    def enqueue(self, text: str) -> None:
        self.messages.append(text)


class TelegramBot(Notifier):
    def __init__(self, settings: Settings,
                 status_cb: Optional[StrCallback] = None,
                 schedule_cb: Optional[StrCallback] = None,
                 mute_cb: Optional[MuteCallback] = None):
        self.s = settings
        self.token = settings.telegram_bot_token.strip()
        self.chat_id = str(settings.telegram_chat_id).strip()
        self.status_cb = status_cb
        self.schedule_cb = schedule_cb
        self.mute_cb = mute_cb
        self._queue: "asyncio.Queue[str]" = asyncio.Queue()
        self._tasks: List[asyncio.Task] = []
        self._client: Optional[httpx.AsyncClient] = None
        self._offset = 0

    @property
    def enabled(self) -> bool:
        return bool(self.s.telegram_enabled and self.token and self.chat_id)

    @property
    def _api(self) -> str:
        return f"https://api.telegram.org/bot{self.token}"

    # ---- життєвий цикл ----
    async def start(self) -> None:
        if not self.enabled:
            log.info("Telegram вимкнено або не налаштовано — сповіщення не надсилаються.")
            return
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(35.0))
        self._tasks.append(asyncio.create_task(self._sender_worker(), name="tg-sender"))
        self._tasks.append(asyncio.create_task(self._command_worker(), name="tg-commands"))
        log.info("Telegram-бот запущено (chat_id=%s).", self.chat_id)

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        self._tasks.clear()
        if self._client:
            await self._client.aclose()
            self._client = None

    # ---- надсилання ----
    def enqueue(self, text: str) -> None:
        if not self.enabled:
            log.info("[Telegram off] %s", text)
            return
        self._queue.put_nowait(text)

    async def send_now(self, text: str) -> bool:
        """Надіслати одразу (для кнопки «тестове повідомлення»)."""
        if not self.enabled:
            log.info("[Telegram off] %s", text)
            return False
        own = False
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(35.0))
            own = True
        try:
            return await self._do_send(text)
        finally:
            if own and self._client:
                await self._client.aclose()
                self._client = None

    async def _sender_worker(self) -> None:
        backoff = 5
        while True:
            text = await self._queue.get()
            ok = False
            for attempt in range(1, 6):
                try:
                    ok = await self._do_send(text)
                    if ok:
                        break
                except Exception as exc:  # noqa: BLE001
                    log.warning("Telegram: помилка надсилання (спроба %s): %s", attempt, exc)
                await asyncio.sleep(min(backoff * attempt, 60))
            if not ok:
                # Повернути в чергу один раз із довшою паузою — не губимо подію.
                log.error("Telegram: не вдалося надіслати після повторів, відкладаю.")
                await asyncio.sleep(60)
                self._queue.put_nowait(text)
            self._queue.task_done()

    async def _do_send(self, text: str) -> bool:
        assert self._client is not None
        resp = await self._client.post(
            f"{self._api}/sendMessage",
            json={"chat_id": self.chat_id, "text": text,
                  "parse_mode": "HTML", "disable_web_page_preview": True},
        )
        if resp.status_code == 429:
            retry_after = int(resp.json().get("parameters", {}).get("retry_after", 15))
            log.warning("Telegram ліміт 429, чекаю %s с", retry_after)
            await asyncio.sleep(retry_after)
            return False
        data = resp.json()
        if not data.get("ok"):
            log.warning("Telegram API ok=false: %s", data.get("description"))
            return False
        return True

    # ---- команди ----
    async def _command_worker(self) -> None:
        assert self._client is not None
        while True:
            try:
                resp = await self._client.get(
                    f"{self._api}/getUpdates",
                    params={"offset": self._offset, "timeout": 30,
                            "allowed_updates": '["message"]'},
                )
                data = resp.json()
                if not data.get("ok"):
                    await asyncio.sleep(5)
                    continue
                for upd in data.get("result", []):
                    self._offset = upd["update_id"] + 1
                    await self._handle_update(upd)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("Telegram getUpdates помилка: %s", exc)
                await asyncio.sleep(5)

    async def _handle_update(self, upd: dict) -> None:
        msg = upd.get("message") or {}
        chat = msg.get("chat") or {}
        if str(chat.get("id")) != self.chat_id:
            log.info("Ігнорую повідомлення від стороннього chat_id=%s", chat.get("id"))
            return
        text = (msg.get("text") or "").strip()
        if not text.startswith("/"):
            return
        cmd, *args = text.split()
        cmd = cmd.lstrip("/").split("@")[0].lower()
        try:
            if cmd == "status" and self.status_cb:
                self.enqueue(await self.status_cb())
            elif cmd == "schedule" and self.schedule_cb:
                self.enqueue(await self.schedule_cb())
            elif cmd == "mute" and self.mute_cb:
                minutes = _parse_duration(args[0]) if args else 120
                self.enqueue(await self.mute_cb(minutes))
            elif cmd == "start":
                self.enqueue("Бот моніторингу інвертора активний.\n"
                             "Команди: /status, /schedule, /mute 2h")
            else:
                self.enqueue("Невідома команда. Доступні: /status, /schedule, /mute 2h")
        except Exception as exc:  # noqa: BLE001
            log.warning("Помилка обробки команди %s: %s", cmd, exc)


def _parse_duration(text: str) -> int:
    """'2h' -> 120, '30m' -> 30, '90' -> 90 (хвилини)."""
    text = text.strip().lower()
    try:
        if text.endswith("h"):
            return int(float(text[:-1]) * 60)
        if text.endswith("m"):
            return int(float(text[:-1]))
        return int(float(text))
    except ValueError:
        return 120
