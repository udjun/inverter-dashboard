"""Джерело deye_openapi — офіційний Deye Cloud OpenAPI (appId/appSecret).
Реалізовано як робочий каркас «на майбутнє»: структура та перевірка `success`
у тілі відповіді готові; за потреби уточніть ендпоінти під вашу версію OpenAPI.
"""
from __future__ import annotations

import hashlib
import logging
import time
from datetime import datetime, timezone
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
        # email/пароль можна не дублювати: якщо DEYE_OPENAPI_* порожні — беремо
        # ті самі, що для deye_account (DEYE_EMAIL / DEYE_PASSWORD).
        email = self.s.deye_openapi_email or self.s.deye_email
        password = self.s.deye_openapi_password or self.s.deye_password
        if not (email and password):
            raise DeyeOpenApiError("Не задано email/пароль (DEYE_EMAIL/DEYE_PASSWORD)")
        # Формат за офіційним прикладом Deye: appSecret, email, companyId, password.
        # companyId="0" -> персональний токен (без companyId повертається той самий).
        payload = {
            "appSecret": self.s.deye_openapi_app_secret,
            "email": email,
            "companyId": "0",
            "password": _sha256(password),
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

        def val(key: str) -> Optional[float]:
            v = rt.get(key)
            if v is None:
                return None
            try:
                return float(v)
            except (TypeError, ValueError):
                return None

        pv_power = val("generationPower") or 0.0
        load_power = val("consumptionPower") or 0.0
        soc_raw = rt.get("batterySOC", rt.get("batterySoc"))
        battery_soc = float(soc_raw) if soc_raw is not None else 0.0

        # потужність батареї: batteryPower (+розряд / -заряд); якщо 0 —
        # відновлюємо з chargePower/dischargePower.
        battery_power = val("batteryPower") or 0.0
        charge = val("chargePower") or 0.0
        discharge = val("dischargePower") or 0.0
        if battery_power == 0.0 and (charge or discharge):
            battery_power = discharge - charge

        # мережа: wirePower (нетто на межі), інакше gridPower / purchasePower.
        grid_nums = [v for v in (val("wirePower"), val("gridPower"), val("purchasePower"))
                     if v is not None]
        grid_power = grid_nums[0] if grid_nums else 0.0

        # «Світло є/немає». Станційний API Deye не віддає напругу мережі, тож
        # визначаємо за потоком на межі з мережею:
        #   є ненульовий обмін -> мережа є; усе по нулях і батарея живить дім ->
        #   відключення; взагалі немає даних про мережу -> ймовірне відключення.
        if grid_nums:
            if max(abs(x) for x in grid_nums) >= 1.0:
                grid_present = True
            else:
                grid_present = not (discharge > 0 or (battery_power > 0 and load_power > 0))
        else:
            grid_present = False

        # свіжість: якщо логер давно не звітував — вважаємо джерело offline
        online = True
        lut = val("lastUpdateTime")
        if lut:
            age = datetime.now(tz=timezone.utc).timestamp() - lut
            if age > 900:
                online = False

        return InverterSnapshot(
            ts=datetime.now(self.tz),
            online=online,
            grid_present=grid_present,
            grid_voltage=None,  # недоступна у станційному API (device-ендпоінти закриті для цього app)
            pv_power=pv_power,
            grid_power=grid_power,
            battery_power=battery_power,
            load_power=load_power,
            battery_soc=battery_soc,
            battery_capacity_kwh=self.s.battery_capacity_kwh,
            raw=rt,
        )
