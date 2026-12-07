"""Джерело deye_local — пряме читання Wi-Fi-логера Deye/Solarman (LSW-3/LSE)
по локальній мережі через Modbus-TCP (порт 8899), без хмари Deye.

Переваги перед хмарним OpenAPI:
  * дані кожне опитування напряму з інвертора (секунди, а не ~5 хв через хмару);
  * миттєве виявлення зникнення світла (напруга мережі падає в 0 одразу);
  * не залежить від доступності серверів Deye.

Бібліотека pysolarmanv5 синхронна (блокуючі сокети), тому читання
виконується в окремому потоці (asyncio.to_thread). З'єднання тримається
постійним (одне на логер) і перевідкривається лише після помилки — щоб при
частому опитуванні (кожні кілька секунд) не вичерпати ліміт з'єднань логера.

Карту регістрів (holding, 0x03) підтверджено зіставленням із показаннями
хмари для цього інвертора (одна фаза, SOC у регістрі 184 — «low» карта Deye):
BMS-блок 312-319 та сумарні лічильники 72-75 звірено до значення.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

from .base import InverterSource
from ..config import Settings
from ..models import InverterSnapshot

log = logging.getLogger("source.deye_local")


class DeyeLocalError(RuntimeError):
    pass


def _s16(v: int) -> int:
    """Беззнакове слово Modbus -> знакове 16-біт."""
    return v - 65536 if v >= 32768 else v


# --- Карта регістрів (holding, функція 0x03) ---
# Зчитуємо кількома суміжними блоками (start, count), щоб не робити багато
# дрібних запитів і не читати великі діапазони зайвих регістрів.
_BLOCKS = [
    (70, 46),    # 70..115: добові лічильники(70,71,76,77,84,108), сумарні(72-75), частота(79), темп.інв.(90)
    (150, 45),   # 150..194: напруга мережі(150), потужність мережі(169), навантаження(178),
                 #           батарея(182-184,190,191), PV(186,187)
    (200, 8),    # 200..207: блок налаштувань батареї — номінальна ємність(204)
    (312, 8),    # 312..319: BMS-блок (напруга заряду, ліміти струму, напруга/струм/темп. BMS)
]


class DeyeLocalSource(InverterSource):
    name = "deye_local"

    def __init__(self, settings: Settings):
        self.s = settings
        self.tz = ZoneInfo(settings.timezone)
        self.host = (settings.deye_local_host or "").strip()
        serial = str(settings.deye_local_serial or "").strip()
        if not self.host or not serial:
            raise DeyeLocalError(
                "deye_local: задайте DEYE_LOCAL_HOST (IP логера) та "
                "DEYE_LOCAL_SERIAL (серійний номер логера) у .env.")
        try:
            self.serial = int(serial)
        except ValueError as exc:
            raise DeyeLocalError(
                f"deye_local: DEYE_LOCAL_SERIAL має бути числом, отримано {serial!r}.") from exc
        self.port = int(settings.deye_local_port or 8899)
        self.slave_id = int(settings.deye_local_mb_slave_id or 1)
        self.timeout = float(settings.deye_local_timeout_seconds or 8)
        self._modbus = None  # постійне з'єднання (створюється лениво)

    async def fetch(self) -> InverterSnapshot:
        blocks = await asyncio.to_thread(self._read_blocking)
        return self._build(blocks)

    async def aclose(self) -> None:
        if self._modbus is not None:
            modbus, self._modbus = self._modbus, None
            try:
                await asyncio.to_thread(modbus.disconnect)
            except Exception:  # noqa: BLE001
                pass

    # --- Блокуюче читання (у потоці) ---
    def _read_blocking(self) -> Dict[int, List[int]]:
        # Імпорт усередині, щоб відсутність бібліотеки не ламала інші джерела.
        from pysolarmanv5 import PySolarmanV5

        if self._modbus is None:
            self._modbus = PySolarmanV5(
                self.host, self.serial, port=self.port, mb_slave_id=self.slave_id,
                socket_timeout=self.timeout, verbose=False, auto_reconnect=False,
            )
        modbus = self._modbus
        try:
            out: Dict[int, List[int]] = {}
            for start, count in _BLOCKS:
                out[start] = modbus.read_holding_registers(
                    register_addr=start, quantity=count)
        except Exception:
            # Скинути з'єднання, щоб наступне опитування перепідключилося.
            try:
                modbus.disconnect()
            except Exception:  # noqa: BLE001
                pass
            self._modbus = None
            raise
        return out

    # --- Перетворення регістрів у знімок ---
    def _build(self, blocks: Dict[int, List[int]]) -> InverterSnapshot:
        flat: Dict[int, int] = {}
        for start, regs in blocks.items():
            for i, v in enumerate(regs):
                flat[start + i] = v

        def u(addr: int, scale: float = 1.0) -> Optional[float]:
            v = flat.get(addr)
            return None if v is None else round(v * scale, 3)

        def sgn(addr: int, scale: float = 1.0) -> Optional[float]:
            v = flat.get(addr)
            return None if v is None else round(_s16(v) * scale, 3)

        def temp(addr: int) -> Optional[float]:
            v = flat.get(addr)
            return None if v is None else round((v - 1000) / 10.0, 1)

        def u32(lo: int, hi: int, scale: float = 1.0) -> Optional[float]:
            l, h = flat.get(lo), flat.get(hi)
            if l is None or h is None:
                return None
            return round((l | (h << 16)) * scale, 3)

        # Потужності (Вт)
        pv_power = round((u(186) or 0.0) + (u(187) or 0.0), 1)
        grid_power = sgn(169) or 0.0            # >0 — імпорт з мережі
        battery_power = sgn(190) or 0.0         # >0 — розряд, <0 — заряд
        load_direct = u(178)
        if load_direct and load_direct > 0:
            load_power = load_direct
        else:
            # Запасний варіант — з балансу потужностей (як у хмарному джерелі).
            load_power = max(0.0, pv_power + grid_power + battery_power)

        # Батарея
        battery_soc = u(184) or 0.0
        battery_voltage = u(183, 0.01)
        battery_current = sgn(191, 0.01)
        battery_temp = temp(182)

        # Мережа / система
        grid_voltage = u(150, 0.1)
        grid_frequency = u(79, 0.01)
        inverter_temp = temp(90)

        # Добові лічильники (кВт·год), scale 0.1
        daily_charge = u(70, 0.1)
        daily_discharge = u(71, 0.1)
        daily_import = u(76, 0.1)
        daily_export = u(77, 0.1)
        daily_consumption = u(84, 0.1)
        daily_pv = u(108, 0.1)

        # --- BMS-деталі (блок 312-319 + сумарні 72-75 + ємність 204) ---
        bms_charge_voltage = u(312, 0.01)
        bms_charge_current_limit = u(314)        # А (динамічний ліміт BMS)
        bms_discharge_current_limit = u(315)     # А
        bms_voltage = u(317, 0.01)
        battery_rated_capacity_ah = u(204)       # А·год (налаштування батареї)
        total_charge_kwh = u32(72, 73, 0.1)
        total_discharge_kwh = u32(74, 75, 0.1)
        # Прошивка BMS через локальний Modbus надійно не читається — лишаємо None.

        # «Світло є/немає» — за напругою мережі: при зникненні падає в 0.
        if grid_voltage is not None:
            grid_present = grid_voltage > 150
        else:
            grid_present = abs(grid_power) > 1

        # Потужність генератора. Окремий регістр GEN-порту в цій «low»-карті
        # надійно не ідентифікований, тож виводимо її з балансу потужностей:
        # джерела = навантаження + заряд батареї − сонце − мережа
        # (знаки: grid_power >0 імпорт, battery_power >0 розряд / <0 заряд).
        # Генератор працює лише коли мережі немає (GEN і GRID на вході інвертора
        # взаємовиключні), тож рахуємо тільки при grid_present=False — це прибирає
        # хибні значення від шуму вимірювань під час штатної роботи від мережі.
        # Коли генератора немає, залишок балансу сам виходить ~0.
        gen_power = 0.0
        if not grid_present:
            resid = (load_power - pv_power - grid_power - battery_power)
            if resid > self.s.gen_power_min_w:
                gen_power = round(resid, 1)

        # Напруга та частота GEN-порту. Регістри підтверджено емпірично для цієї
        # «low»-карти (звірено на переході генератор↔мережа):
        #   reg 148 — напруга GEN (×0.1 В): ~220 В під час генератора, ~10 В без нього;
        #   reg 192 — частота активного AC-джерела (×0.01 Гц): = частота генератора,
        #             коли живить генератор (мережі немає), інакше частота мережі.
        # Показуємо лише коли мережі немає (GEN і GRID взаємовиключні на вході),
        # щоб у штатному режимі від мережі не плутати з її параметрами.
        gen_voltage = None
        gen_frequency = None
        if not grid_present:
            gen_voltage = u(148, 0.1)
            gen_frequency = u(192, 0.01)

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
            grid_frequency=grid_frequency,
            inverter_temp=inverter_temp,
            battery_temp=battery_temp,
            battery_voltage=battery_voltage,
            bms_voltage=bms_voltage,
            battery_current=battery_current,
            rated_power=self.s.inverter_rated_power_w,
            daily_pv_kwh=daily_pv,
            daily_consumption_kwh=daily_consumption,
            daily_charge_kwh=daily_charge,
            daily_discharge_kwh=daily_discharge,
            daily_grid_import_kwh=daily_import,
            daily_grid_export_kwh=daily_export,
            bms_charge_voltage=bms_charge_voltage,
            bms_charge_current_limit=bms_charge_current_limit,
            bms_discharge_current_limit=bms_discharge_current_limit,
            battery_rated_capacity_ah=battery_rated_capacity_ah,
            total_charge_kwh=total_charge_kwh,
            total_discharge_kwh=total_discharge_kwh,
            gen_power=gen_power,
            gen_voltage=gen_voltage,
            gen_frequency=gen_frequency,
        )
