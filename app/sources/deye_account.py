"""Джерело deye_account — неофіційний вхід у Deye Cloud (платформа Solarman)
за e-mail і паролем. Токен кешується й автооновлюється. Успіх перевіряється
за полем `success` у ТІЛІ відповіді, а не лише за HTTP-статусом.

УВАГА: це неофіційний API. Назви ендпоінтів/полів можуть відрізнятися залежно
від регіону та конкретної станції. Базовий URL і, за потреби, appId/appSecret
налаштовуються в .env. Перевірений режим за замовчуванням — demo.
Деякі регіональні застосунки вимагають app-рівневих appId/appSecret навіть для
входу за логіном/паролем — тоді заповніть DEYE_ACCOUNT_APP_ID / _APP_SECRET.
"""
from __future__ import annotations

import hashlib
import logging
import time
from datetime import datetime
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo

import httpx

from .base import InverterSource
from ..config import Settings
from ..models import InverterSnapshot

log = logging.getLogger("source.deye_account")


class DeyeApiError(RuntimeError):
    pass


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class DeyeAccountSource(InverterSource):
    name = "deye_account"

    def __init__(self, settings: Settings):
        self.s = settings
        self.tz = ZoneInfo(settings.timezone)
        self.base = settings.deye_account_base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            base_url=self.base,
            timeout=httpx.Timeout(20.0),
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        self._token: Optional[str] = None
        self._refresh_token: Optional[str] = None
        self._token_exp: float = 0.0          # unix time закінчення
        self._station_id: Optional[str] = settings.deye_station_id or None

    async def aclose(self) -> None:
        await self._client.aclose()

    # ---- низькорівневий POST із перевіркою success у тілі ----
    async def _post(self, path: str, payload: Dict[str, Any],
                    auth: bool = True, params: Optional[dict] = None) -> Dict[str, Any]:
        headers = {}
        if auth:
            if not self._token:
                await self._login()
            headers["Authorization"] = f"bearer {self._token}"
        resp = await self._client.post(path, json=payload, params=params, headers=headers)
        # Не покладаємося лише на HTTP-статус.
        try:
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            raise DeyeApiError(
                f"{path}: невалідна відповідь (HTTP {resp.status_code})") from exc
        if isinstance(data, dict) and data.get("success") is False:
            msg = data.get("msg") or data.get("error") or data.get("code")
            raise DeyeApiError(f"{path}: success=false ({msg})")
        if resp.status_code >= 400 and not (isinstance(data, dict) and data.get("success")):
            raise DeyeApiError(f"{path}: HTTP {resp.status_code}")
        return data

    async def _login(self) -> None:
        if not self.s.deye_email or not self.s.deye_password:
            raise DeyeApiError("Не задано DEYE_EMAIL / DEYE_PASSWORD у .env")
        params = {"language": "en"}
        if self.s.deye_account_app_id:
            params["appId"] = self.s.deye_account_app_id
        payload: Dict[str, Any] = {
            "email": self.s.deye_email,
            "password": _sha256(self.s.deye_password),
        }
        if self.s.deye_account_app_secret:
            payload["appSecret"] = self.s.deye_account_app_secret
        data = await self._post("/account/v1.0/token", payload, auth=False, params=params)
        token = data.get("access_token") or data.get("accessToken")
        if not token:
            raise DeyeApiError("Вхід без токена у відповіді")
        self._token = token
        self._refresh_token = data.get("refresh_token") or data.get("refreshToken")
        expires_in = int(data.get("expires_in") or data.get("expiresIn") or 3600)
        # оновлюємо завчасно (за 120 с до закінчення)
        self._token_exp = time.time() + max(60, expires_in - 120)
        log.info("Deye: вхід успішний, токен дійсний ~%s с", expires_in)

    async def _ensure_token(self) -> None:
        if self._token and time.time() < self._token_exp:
            return
        # Спроба оновити за refresh_token, інакше — повторний логін.
        if self._refresh_token:
            try:
                params = {"language": "en"}
                if self.s.deye_account_app_id:
                    params["appId"] = self.s.deye_account_app_id
                data = await self._post(
                    "/account/v1.0/token",
                    {"grant_type": "refresh_token", "refresh_token": self._refresh_token},
                    auth=False, params=params,
                )
                token = data.get("access_token") or data.get("accessToken")
                if token:
                    self._token = token
                    self._refresh_token = (data.get("refresh_token")
                                           or data.get("refreshToken") or self._refresh_token)
                    expires_in = int(data.get("expires_in") or data.get("expiresIn") or 3600)
                    self._token_exp = time.time() + max(60, expires_in - 120)
                    return
            except DeyeApiError as exc:
                log.warning("Deye: оновлення токена не вдалося (%s), повторний вхід", exc)
        self._token = None
        await self._login()

    async def _ensure_station(self) -> str:
        if self._station_id:
            return self._station_id
        data = await self._post("/station/v1.0/list", {"page": 1, "size": 20})
        stations = data.get("stationList") or data.get("list") or []
        if not stations:
            raise DeyeApiError("Немає станцій на акаунті")
        self._station_id = str(stations[0].get("id") or stations[0].get("stationId"))
        log.info("Deye: використовую станцію %s", self._station_id)
        return self._station_id

    async def fetch(self) -> InverterSnapshot:
        await self._ensure_token()
        station_id = await self._ensure_station()
        rt = await self._post("/station/v1.0/realTime", {"stationId": station_id})

        def num(*keys: str) -> float:
            for k in keys:
                v = rt.get(k)
                if v is not None:
                    try:
                        return float(v)
                    except (TypeError, ValueError):
                        pass
            return 0.0

        pv_power = num("generationPower", "pvPower")
        load_power = num("usePower", "consumptionPower", "loadPower")
        grid_power = num("gridPower", "wirePower", "purchasePower")
        battery_power = num("batteryPower", "chargePower")
        battery_soc = num("batterySoc", "soc")

        # Спроба дістати напругу/частоту мережі для визначення «світло є/немає».
        grid_voltage: Optional[float] = None
        try:
            cd = await self._post("/device/v1.0/currentData", {"stationId": station_id})
            for item in (cd.get("dataList") or []):
                key = str(item.get("key") or item.get("name") or "")
                if "Grid_Voltage" in key or "AC_Voltage" in key or "Volt" in key:
                    try:
                        grid_voltage = float(item.get("value"))
                        break
                    except (TypeError, ValueError):
                        continue
        except DeyeApiError:
            pass

        # Визначення наявності мережі: за напругою, якщо є; інакше — евристика.
        if grid_voltage is not None:
            grid_present = grid_voltage > 150
        else:
            # Без напруги: якщо немає обміну з мережею і батарея розряджається —
            # ймовірно, відключення. Це наближення; точніше — через напругу.
            grid_present = abs(grid_power) > 15 or pv_power > load_power

        return InverterSnapshot(
            ts=datetime.now(self.tz),
            online=True,
            grid_present=grid_present,
            grid_voltage=grid_voltage,
            pv_power=pv_power,
            grid_power=grid_power,
            battery_power=battery_power,
            load_power=load_power,
            battery_soc=battery_soc,
            battery_capacity_kwh=self.s.battery_capacity_kwh,
            raw=rt,
        )
