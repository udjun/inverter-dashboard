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
        self._device_sn: Optional[str] = None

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

    async def _ensure_device(self) -> str:
        """Знайти serial інвертора через station/listWithDevice (кешується)."""
        if self._device_sn:
            return self._device_sn
        data = await self._post("/v1.0/station/listWithDevice",
                                {"page": 1, "size": 10, "deviceType": "INVERTER"})
        for st in (data.get("stationList") or data.get("list") or []):
            for d in (st.get("deviceListItems") or st.get("deviceList") or []):
                sn = d.get("deviceSn") or d.get("sn")
                if sn:
                    self._device_sn = str(sn)
                    log.info("Deye OpenAPI: інвертор %s", self._device_sn)
                    return self._device_sn
        raise DeyeOpenApiError("Не знайдено інвертора на акаунті")

    async def fetch(self) -> InverterSnapshot:
        sn = await self._ensure_device()
        resp = await self._post("/v1.0/device/latest", {"deviceList": [sn]})
        devs = resp.get("deviceDataList") or []
        if not devs:
            raise DeyeOpenApiError("Порожня відповідь device/latest")
        dev = devs[0]
        data: Dict[str, Any] = {}
        for item in dev.get("dataList", []):
            k = item.get("key")
            if k is not None:
                data[k] = item.get("value")

        def f(*keys: str) -> Optional[float]:
            for k in keys:
                v = data.get(k)
                if v not in (None, ""):
                    try:
                        return float(v)
                    except (TypeError, ValueError):
                        continue
            return None

        pv_power = f("TotalDCInputPower") or 0.0
        grid_power = f("TotalGridPower") or 0.0        # >0 — споживання з мережі
        battery_power = f("BatteryPower") or 0.0       # >0 — розряд, <0 — заряд
        # Споживання дому. Частина інверторів Deye не віддає його через OpenAPI
        # напряму (TotalConsumptionPower/UPSLoadPower = 0 або відсутнє). Тоді
        # рахуємо з балансу потужностей: дім = сонце + мережа(імпорт) + батарея(розряд).
        load_direct = f("TotalConsumptionPower", "UPSLoadPower")
        if load_direct and load_direct > 0:
            load_power = load_direct
        else:
            load_power = max(0.0, pv_power + grid_power + battery_power)
        battery_soc = f("SOC", "BMSSOC") or 0.0
        grid_voltage = f("GridVoltageL1L2", "ACVoltageRUA")
        grid_frequency = f("GridFrequency", "ACOutputFrequencyR")
        battery_voltage = f("BatteryVoltage")
        bms_voltage = f("BMSVoltage")
        battery_current = f("BatteryCurrent")
        inverter_temp = f("DC Temperature", "AC Temperature")
        battery_temp = f("Temperature- Battery", "BMSTemperature")
        rated_power = f("RatedPower") or self.s.inverter_rated_power_w
        gen_power = f("TotalGenPower")
        gen_voltage = f("GenVoltage")
        daily_pv = f("PVDailyPowerGenerationActive", "DailyActiveProduction")
        daily_cons = f("DailyConsumption")
        daily_chg = f("DailyChargingEnergy")
        daily_dis = f("DailyDischargingEnergy")
        daily_imp = f("DailyEnergyPurchased")
        daily_exp = f("DailyGridFeedIn")
        # --- Детальні дані BMS батарей (зведено по банку) ---
        bms_charge_voltage = f("BMSChargeVoltage")
        bms_charge_current_limit = f("ChargeCurrentLimit")
        bms_discharge_current_limit = f("DischargeCurrentLimit")
        battery_rated_capacity_ah = f("BatteryRatedCapacity")
        bms_firmware = data.get("LithiumBatteryVersionNumber") or None
        total_charge_kwh = f("TotalChargeEnergy")
        total_discharge_kwh = f("TotalDischargeEnergy")

        # «Світло є/немає»: надійно — за реле мережі; інакше за напругою.
        relay = str(data.get("GridRelayStatus") or "").strip().lower()
        if relay:
            grid_present = relay in ("pull-in", "pullin", "closed", "on", "1", "connected")
        elif grid_voltage is not None:
            grid_present = grid_voltage > 150
        else:
            grid_present = abs(grid_power) > 1

        online = dev.get("deviceState", 1) == 1
        ct = dev.get("collectionTime")
        if ct:
            try:
                if datetime.now(tz=timezone.utc).timestamp() - float(ct) > 900:
                    online = False
            except (TypeError, ValueError):
                pass

        return InverterSnapshot(
            ts=datetime.now(self.tz),
            online=online,
            grid_present=grid_present,
            grid_voltage=grid_voltage,
            pv_power=pv_power,
            grid_power=grid_power,
            battery_power=battery_power,
            load_power=load_power,
            battery_soc=battery_soc,
            battery_capacity_kwh=self.s.battery_capacity_kwh,
            grid_frequency=grid_frequency,
            inverter_temp=inverter_temp,
            battery_temp=battery_temp,
            battery_voltage=battery_voltage,
            bms_voltage=bms_voltage,
            battery_current=battery_current,
            rated_power=rated_power,
            gen_power=gen_power,
            gen_voltage=gen_voltage,
            daily_pv_kwh=daily_pv,
            daily_consumption_kwh=daily_cons,
            daily_charge_kwh=daily_chg,
            daily_discharge_kwh=daily_dis,
            daily_grid_import_kwh=daily_imp,
            daily_grid_export_kwh=daily_exp,
            bms_charge_voltage=bms_charge_voltage,
            bms_charge_current_limit=bms_charge_current_limit,
            bms_discharge_current_limit=bms_discharge_current_limit,
            battery_rated_capacity_ah=battery_rated_capacity_ah,
            bms_firmware=bms_firmware,
            total_charge_kwh=total_charge_kwh,
            total_discharge_kwh=total_discharge_kwh,
            raw=data,
        )
