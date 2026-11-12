"""Джерело deye_openapi — офіційний Deye Cloud OpenAPI (appId/appSecret).
Реалізовано як робочий каркас «на майбутнє»: структура та перевірка `success`
у тілі відповіді готові; за потреби уточніть ендпоінти під вашу версію OpenAPI.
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

log = logging.getLogger("source.deye_openapi")


class DeyeOpenApiError(RuntimeError):
    pass


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class DeyeOpenApiSource(InverterSource):
    name = "deye_openapi"

    def __init__(self, settings: Settings):
        self.s = settings
        self.tz = ZoneInfo(settings.timezone)
        self.base = settings.deye_openapi_base_url.rstrip("/")
        if not (settings.deye_openapi_app_id and settings.deye_openapi_app_secret):
            raise DeyeOpenApiError(
                "deye_openapi: задайте DEYE_OPENAPI_APP_ID та DEYE_OPENAPI_APP_SECRET "
                "у .env (див. розробницький портал Deye Cloud).")
        self._client = httpx.AsyncClient(
            base_url=self.base,
            timeout=httpx.Timeout(20.0),
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        self._token: Optional[str] = None
        self._token_exp: float = 0.0
        self._station_id: Optional[str] = settings.deye_openapi_station_id or None

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _post(self, path: str, payload: Dict[str, Any], auth: bool = True,
                    params: Optional[dict] = None) -> Dict[str, Any]:
        headers = {}
        if auth:
            await self._ensure_token()
            headers["Authorization"] = f"bearer {self._token}"
        resp = await self._client.post(path, json=payload, params=params, headers=headers)
        try:
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            raise DeyeOpenApiError(f"{path}: невалідна відповідь (HTTP {resp.status_code})") from exc
        if isinstance(data, dict) and data.get("success") is False:
            raise DeyeOpenApiError(f"{path}: success=false ({data.get('msg') or data.get('code')})")
        return data

    async def _ensure_token(self) -> None:
        if self._token and time.time() < self._token_exp:
            return
        params = {"appId": self.s.deye_openapi_app_id}
        payload = {
            "appSecret": self.s.deye_openapi_app_secret,
            "email": self.s.deye_openapi_email,
            "password": _sha256(self.s.deye_openapi_password),
            "grantType": "password",
        }
        data = await self._post("/v1.0/account/token", payload, auth=False, params=params)
        token = data.get("accessToken") or data.get("access_token")
        if not token:
            raise DeyeOpenApiError("OpenAPI: токен не отримано")
        self._token = token
        expires_in = int(data.get("expiresIn") or data.get("expires_in") or 5184000)
        self._token_exp = time.time() + max(60, min(expires_in, 86400) - 120)

    async def _ensure_station(self) -> str:
        if self._station_id:
            return self._station_id
        data = await self._post("/v1.0/station/list", {"page": 1, "size": 10})
        stations = data.get("stationList") or data.get("list") or []
        if not stations:
            raise DeyeOpenApiError("OpenAPI: немає станцій")
        self._station_id = str(stations[0].get("id"))
        return self._station_id

    async def fetch(self) -> InverterSnapshot:
        station_id = await self._ensure_station()
        rt = await self._post("/v1.0/station/latest", {"stationId": station_id})

        def num(*keys: str) -> float:
            for k in keys:
                v = rt.get(k)
                if v is not None:
                    try:
                        return float(v)
                    except (TypeError, ValueError):
                        pass
            return 0.0

        grid_voltage = num("gridVoltage") or None
        grid_present = (grid_voltage or 0) > 150 if grid_voltage else abs(num("gridPower")) > 15
        return InverterSnapshot(
            ts=datetime.now(self.tz),
            online=True,
            grid_present=grid_present,
            grid_voltage=grid_voltage,
            pv_power=num("generationPower", "pvPower"),
            grid_power=num("gridPower", "wirePower"),
            battery_power=num("batteryPower"),
            load_power=num("usePower", "consumptionPower"),
            battery_soc=num("batterySoc", "soc"),
            battery_capacity_kwh=self.s.battery_capacity_kwh,
            raw=rt,
        )
