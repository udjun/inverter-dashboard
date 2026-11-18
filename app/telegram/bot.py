"""Telegram: надсилання сповіщень (з чергою й повторами) та обробка команд.

Безпека:
  - сповіщення надсилаються лише у дозволені чати з TELEGRAM_CHAT_ID (.env),
    де може бути один або кілька chat_id через кому;
  - команди приймаються лише від цих chat_id; відповідь іде тому, хто запитав;
    /mute доступний лише власнику (перший chat_id у списку);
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
                 mute_cb: Optional[MuteCallback] = None,
                 *, token: Optional[str] = None,
                 chat_ids: Optional[List[str]] = None,
                 enabled: Optional[bool] = None,
                 commands_enabled: bool = True):
        self.s = settings
        # token/chat_ids можна перевизначити (другий бот для окремого каналу).
        self.token = (token if token is not None else settings.telegram_bot_token).strip()
        self.chat_ids = list(chat_ids if chat_ids is not None else settings.telegram_chat_ids)
        # Для другого бота вмикання не залежить від основного TELEGRAM_ENABLED.
        self._enabled_override = enabled
        self.commands_enabled = commands_enabled
        # Власник (може керувати /mute) — перший chat_id у списку.
        self.owner_id = self.chat_ids[0] if self.chat_ids else ""
        self.status_cb = status_cb
        self.schedule_cb = schedule_cb
        self.mute_cb = mute_cb
        # У черзі — пара (кому надіслати, текст). Broadcast = всі chat_ids.
        self._queue: "asyncio.Queue[tuple[List[str], str]]" = asyncio.Queue()
        self._tasks: List[asyncio.Task] = []
        self._client: Optional[httpx.AsyncClient] = None
        self._offset = 0

    @property
    def enabled(self) -> bool:
        gate = self.s.telegram_enabled if self._enabled_override is None else self._enabled_override
        return bool(gate and self.token and self.chat_ids)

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
        if self.commands_enabled:
            self._tasks.append(asyncio.create_task(self._command_worker(), name="tg-commands"))
        log.info("Telegram-бот запущено (отримувачі: %s%s).",
                 ", ".join(self.chat_ids), "" if self.commands_enabled else ", лише надсилання")

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        self._tasks.clear()
        if self._client:
            await self._client.aclose()
            self._client = None

    # ---- надсилання ----
    def enqueue(self, text: str) -> None:
        """Розіслати сповіщення всім отримувачам (broadcast)."""
        if not self.enabled:
            log.info("[Telegram off] %s", text)
            return
        self._queue.put_nowait((list(self.chat_ids), text))

    def _reply(self, chat_id: str, text: str) -> None:
        """Надіслати відповідь конкретному чату (на його команду)."""
        self._queue.put_nowait(([str(chat_id)], text))

    async def send_now(self, text: str) -> bool:
        """Надіслати одразу всім отримувачам (для кнопки «тестове повідомлення»)."""
        if not self.enabled:
            log.info("[Telegram off] %s", text)
            return False
        own = False
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(35.0))
            own = True
        try:
            ok = True
            for cid in self.chat_ids:
                if not await self._send_one(cid, text):
                    ok = False
            return ok
        finally:
            if own and self._client:
                await self._client.aclose()
                self._client = None

    async def _sender_worker(self) -> None:
        backoff = 5
        while True:
            targets, text = await self._queue.get()
            pending = list(targets)
            for attempt in range(1, 6):
                failed: List[str] = []
                for cid in pending:
                    try:
                        if not await self._send_one(cid, text):
                            failed.append(cid)
                    except Exception as exc:  # noqa: BLE001
                        log.warning("Telegram: помилка надсилання в %s (спроба %s): %s",
                                    cid, attempt, exc)
                        failed.append(cid)
                pending = failed
                if not pending:
                    break
                await asyncio.sleep(min(backoff * attempt, 60))
            if pending:
                log.error("Telegram: не вдалося надіслати в %s після повторів.", pending)
            self._queue.task_done()

    async def _send_one(self, chat_id: str, text: str) -> bool:
        assert self._client is not None
        resp = await self._client.post(
            f"{self._api}/sendMessage",
            json={"chat_id": chat_id, "text": text,
                  "parse_mode": "HTML", "disable_web_page_preview": True},
        )
        if resp.status_code == 429:
            retry_after = int(resp.json().get("parameters", {}).get("retry_after", 15))
            log.warning("Telegram ліміт 429 (chat %s), чекаю %s с", chat_id, retry_after)
            await asyncio.sleep(retry_after)
            return False
        data = resp.json()
        if not data.get("ok"):
            log.warning("Telegram API ok=false (chat %s): %s", chat_id, data.get("description"))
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
        cid = str(chat.get("id"))
        if cid not in self.chat_ids:
            # Невідомий користувач: підказуємо його chat_id, щоб власник міг
            # додати його в TELEGRAM_CHAT_ID. Даних інвертора при цьому не віддаємо.
            log.info("Повідомлення від чужого chat_id=%s (немає в списку дозволених).", cid)
            try:
                await self._send_one(cid, "🔒 Це приватний бот моніторингу інвертора.\n"
                                          f"Ваш chat_id: <code>{cid}</code>\n"
                                          "Передайте його власнику, щоб отримувати сповіщення.")
            except Exception:  # noqa: BLE001
                pass
            return
        text = (msg.get("text") or "").strip()
        if not text.startswith("/"):
            return
        cmd, *args = text.split()
        cmd = cmd.lstrip("/").split("@")[0].lower()
        try:
            if cmd == "status" and self.status_cb:
                self._reply(cid, await self.status_cb())
            elif cmd == "schedule" and self.schedule_cb:
                self._reply(cid, await self.schedule_cb())
            elif cmd == "mute" and self.mute_cb:
                if cid != self.owner_id:
                    self._reply(cid, "🔕 Вимикати сповіщення може лише власник бота.")
                else:
                    minutes = _parse_duration(args[0]) if args else 120
                    self._reply(cid, await self.mute_cb(minutes))
            elif cmd == "start":
                self._reply(cid, "Бот моніторингу інвертора активний.\n"
                                 "Команди: /status, /schedule, /mute 2h")
            else:
                self._reply(cid, "Невідома команда. Доступні: /status, /schedule, /mute 2h")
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
