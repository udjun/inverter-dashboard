"""Імітація даних інвертора (режим demo). Детермінована за часом доби,
щоб дашборд виглядав «живим» і щоб спрацьовували реальні сповіщення."""
from __future__ import annotations

import math
from datetime import datetime
from zoneinfo import ZoneInfo

from .base import InverterSource
from ..config import Settings
from ..models import InverterSnapshot

# Демо-вікна відключень (година початку, година кінця) за локальним часом.
_DEMO_OUTAGES = [(2, 5), (14, 17), (21, 23)]


class DemoSource(InverterSource):
    name = "demo"

    def __init__(self, settings: Settings):
        self.settings = settings
        self.tz = ZoneInfo(settings.timezone)
        self.capacity = settings.battery_capacity_kwh

    def _grid_present(self, now: datetime) -> bool:
        h = now.hour
        return not any(a <= h < b for a, b in _DEMO_OUTAGES)

    async def fetch(self) -> InverterSnapshot:
        now = datetime.now(self.tz)
        frac = (now.hour * 60 + now.minute) / 1440.0
        grid_present = self._grid_present(now)

        # Сонячна генерація: дзвін із піком ~13:00.
        sun = max(0.0, math.sin(math.pi * (frac - 0.27) / 0.46))
        pv_power = round(4200 * sun * (0.9 + 0.1 * math.sin(now.minute)), 0)
        if pv_power < 0:
            pv_power = 0.0

        # Споживання будинку.
        load_power = round(550 + 250 * abs(math.sin(frac * 6.28)) +
                           40 * math.sin(now.second), 0)

        # Заряд батареї: вища вдень, нижча ввечері/вночі.
        soc = 45 + 40 * math.sin(2 * math.pi * (frac - 0.12))
        if not grid_present:
            soc -= 8
        soc = max(12.0, min(99.0, soc))

        grid_voltage = None
        if grid_present:
            grid_voltage = round(230 + 4 * math.sin(now.second / 9.5), 1)

            # Є мережа: баланс PV -> дім, надлишок у батарею/мережу.
            surplus = pv_power - load_power
            if surplus >= 0:
                battery_power = -min(surplus, 2500.0)       # заряд
                grid_power = -(surplus + battery_power)      # віддача (<=0)
            else:
                battery_power = 0.0
                grid_power = -surplus                        # беремо з мережі (>0)
        else:
            # Немає мережі: батарея + сонце живлять дім.
            grid_voltage = 0.0
            from_pv = min(pv_power, load_power)
            battery_power = max(0.0, load_power - from_pv)   # розряд (>0)
            grid_power = 0.0

        batt_v = round(48.0 + soc * 0.06, 2)       # ~48..54 В
        return InverterSnapshot(
            ts=now,
            online=True,
            grid_present=grid_present,
            grid_voltage=grid_voltage,
            pv_power=pv_power,
            grid_power=round(grid_power, 0),
            battery_power=round(battery_power, 0),
            load_power=load_power,
            battery_soc=round(soc, 1),
            battery_capacity_kwh=self.capacity,
            grid_frequency=round(50.0 + 0.05 * math.sin(now.second / 7.0), 2) if grid_present else None,
            inverter_temp=round(26 + load_power / 220.0, 1),
            battery_temp=round(10 + soc / 25.0, 1),
            battery_voltage=batt_v,
            bms_voltage=round(batt_v - 0.1, 2),
            battery_current=round(battery_power / max(batt_v, 1.0), 2),
            rated_power=self.settings.inverter_rated_power_w,
            gen_power=0.0,
            gen_voltage=0.0,
            daily_pv_kwh=round(frac * 9.0, 1),
            daily_consumption_kwh=round(frac * 7.0, 1),
            daily_charge_kwh=round(frac * 4.0, 1),
            daily_discharge_kwh=round(frac * 3.0, 1),
            daily_grid_import_kwh=round(frac * 2.0, 1),
            daily_grid_export_kwh=round(frac * 1.5, 1),
            raw={"mode": "demo"},
        )
