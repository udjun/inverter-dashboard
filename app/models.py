"""Моделі даних: знімок інвертора та графік відключень."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import List, Optional, Dict, Any


@dataclass
class InverterSnapshot:
    """Єдиний формат даних від будь-якого джерела.

    Потужності — у ватах (Вт). Позитивні/негативні значення:
      - pv_power: генерація сонячних панелей (>=0)
      - grid_power: обмін із мережею. >0 — споживання з мережі, <0 — віддача.
      - battery_power: >0 — розряд (батарея живить дім), <0 — заряд.
      - load_power: споживання будинку (>=0)
    """
    ts: datetime
    online: bool                       # чи вдалося отримати дані від джерела
    grid_present: bool                 # чи є напруга в мережі ("світло є")
    grid_voltage: Optional[float] = None   # В
    pv_power: float = 0.0              # Вт
    grid_power: float = 0.0           # Вт
    battery_power: float = 0.0        # Вт
    load_power: float = 0.0           # Вт
    battery_soc: float = 0.0          # %
    battery_capacity_kwh: Optional[float] = None  # повна ємність, кВт·год
    # --- Стан системи (за наявності в джерелі) ---
    grid_frequency: Optional[float] = None    # Гц
    inverter_temp: Optional[float] = None     # °C
    battery_temp: Optional[float] = None      # °C
    battery_voltage: Optional[float] = None   # В
    bms_voltage: Optional[float] = None       # В
    battery_current: Optional[float] = None   # А (>0 розряд, <0 заряд)
    rated_power: Optional[float] = None        # Вт (номінал інвертора)
    gen_power: Optional[float] = None          # Вт (генератор)
    gen_voltage: Optional[float] = None        # В (генератор, reg148)
    gen_frequency: Optional[float] = None      # Гц (активне AC-джерело, reg192)
    # --- Добова енергія (кВт·год) ---
    daily_pv_kwh: Optional[float] = None
    daily_consumption_kwh: Optional[float] = None
    daily_charge_kwh: Optional[float] = None
    daily_discharge_kwh: Optional[float] = None
    daily_grid_import_kwh: Optional[float] = None
    daily_grid_export_kwh: Optional[float] = None
    # --- Детальні дані BMS батарей (зведено по банку) ---
    bms_charge_voltage: Optional[float] = None       # межа напруги заряду, В
    bms_charge_current_limit: Optional[float] = None  # ліміт струму заряду, А
    bms_discharge_current_limit: Optional[float] = None  # ліміт струму розряду, А
    battery_rated_capacity_ah: Optional[float] = None    # номінальна ємність, А·год
    bms_firmware: Optional[str] = None               # версія прошивки BMS
    total_charge_kwh: Optional[float] = None         # сумарно заряджено, кВт·год
    total_discharge_kwh: Optional[float] = None      # сумарно розряджено, кВт·год
    raw: Dict[str, Any] = field(default_factory=dict)

    @property
    def battery_energy_kwh(self) -> Optional[float]:
        if self.battery_capacity_kwh is None:
            return None
        return round(self.battery_capacity_kwh * self.battery_soc / 100.0, 2)

    @property
    def equivalent_cycles(self) -> Optional[float]:
        """Оцінка еквівалентних повних циклів: сумарний розряд / ємність банку."""
        if self.total_discharge_kwh is None or not self.battery_capacity_kwh:
            return None
        return round(self.total_discharge_kwh / self.battery_capacity_kwh, 1)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["ts"] = self.ts.isoformat()
        d["battery_energy_kwh"] = self.battery_energy_kwh
        d["equivalent_cycles"] = self.equivalent_cycles
        d.pop("raw", None)
        return d


# Статуси погодинних слотів у джерелі графіка (ДТЕК КРЕМ):
#   yes — світло є; no — світла немає; maybe — можливо відключення;
#   first/second — немає перші/другі 30 хв; mfirst/msecond — можливо перші/другі 30 хв.
OFF_STATUSES = {"no", "first", "second"}
MAYBE_STATUSES = {"maybe", "mfirst", "msecond"}


@dataclass
class ScheduleSlot:
    hour: int                 # 0..23 (початок години)
    status: str               # yes|no|maybe|first|second|mfirst|msecond
    start: str                # "HH:MM"
    end: str                  # "HH:MM"

    @property
    def is_off(self) -> bool:
        return self.status in OFF_STATUSES

    @property
    def is_maybe(self) -> bool:
        return self.status in MAYBE_STATUSES


@dataclass
class ScheduleDay:
    date: str                 # YYYY-MM-DD
    label: str                # напр. "Сьогодні", "Завтра"
    slots: List[ScheduleSlot] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "date": self.date,
            "label": self.label,
            "slots": [
                {"hour": s.hour, "status": s.status, "start": s.start,
                 "end": s.end, "is_off": s.is_off, "is_maybe": s.is_maybe}
                for s in self.slots
            ],
        }


@dataclass
class ScheduleResult:
    queue: str
    region: str
    source: str
    updated_at: Optional[str]      # коли оновлено джерело
    dtek_updated: Optional[str]    # коли оновив дані сам ДТЕК
    stale: bool                    # чи дані застарілі
    days: List[ScheduleDay] = field(default_factory=list)
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "queue": self.queue,
            "region": self.region,
            "source": self.source,
            "updated_at": self.updated_at,
            "dtek_updated": self.dtek_updated,
            "stale": self.stale,
            "days": [d.to_dict() for d in self.days],
            "error": self.error,
        }
