"""Формування текстів для /status, /schedule та API-відповідей."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from .config import Settings
from .models import InverterSnapshot, ScheduleResult
from .notify_engine import NotifyEngine

_STATUS_ICONS = {
    "yes": "🟩", "no": "🟥", "maybe": "🟨",
    "first": "🟧", "second": "🟧", "mfirst": "🟨", "msecond": "🟨",
}


def battery_runtime_hours(snap: InverterSnapshot) -> Optional[float]:
    """На скільки вистачить батареї за поточного споживання (год)."""
    energy = snap.battery_energy_kwh
    # При дуже малому споживанні оцінка не має сенсу (прямує в нескінченність).
    if energy is None or snap.load_power < 50:
        return None
    load_kw = snap.load_power / 1000.0
    hours = energy / load_kw
    return round(min(hours, 99.0), 1)


def status_text(s: Settings, snap: Optional[InverterSnapshot],
                engine: NotifyEngine, now: Optional[datetime] = None) -> str:
    if snap is None:
        return "ℹ️ Дані інвертора ще не отримані."
    light = "💡 Світло Є" if snap.grid_present else "🔌 Світла НЕМАЄ"
    dur = engine.get_light_duration(now)
    lines = [f"<b>{light}</b> ({dur})"]
    if snap.grid_voltage is not None:
        lines.append(f"Напруга мережі: {snap.grid_voltage:.0f} В")
    lines.append(f"Батарея: {snap.battery_soc:.0f}%"
                 + (f" ({snap.battery_energy_kwh} кВт·год)"
                    if snap.battery_energy_kwh is not None else ""))
    rt = battery_runtime_hours(snap)
    if rt is not None and not snap.grid_present:
        lines.append(f"Вистачить орієнтовно на {rt} год")
    lines.append(f"Сонце: {snap.pv_power:.0f} Вт · Дім: {snap.load_power:.0f} Вт")
    lines.append(f"Оновлено: {snap.ts.strftime('%H:%M:%S')}")
    return "\n".join(lines)


def schedule_text(sched: Optional[ScheduleResult]) -> str:
    if sched is None or not sched.days:
        return "ℹ️ Графік відключень наразі недоступний."
    out = [f"📅 <b>Графік відключень — черга {sched.queue}</b>"]
    if sched.dtek_updated:
        out.append(f"<i>Дані ДТЕК від {sched.dtek_updated}</i>")
    if sched.stale:
        out.append("⚠️ Дані можуть бути застарілими.")
    for day in sched.days:
        out.append(f"\n<b>{day.label} ({day.date})</b>")
        offs = _off_intervals(day)
        if not offs:
            out.append("  Відключень не заплановано ✅")
        else:
            for a, b in offs:
                out.append(f"  🔴 {a}–{b}")
    return "\n".join(out)


def _off_intervals(day) -> list:
    """Злити суміжні години-відключення в інтервали HH:MM–HH:MM."""
    intervals = []
    start = None
    prev_end = None
    for slot in day.slots:
        if slot.is_off:
            if start is None:
                start = slot.start
            prev_end = slot.end
        else:
            if start is not None:
                intervals.append((start, prev_end))
                start = None
    if start is not None:
        intervals.append((start, prev_end))
    return intervals
