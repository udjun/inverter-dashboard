"""Вибір постачальника графіка за SCHEDULE_PROVIDER у .env."""
from __future__ import annotations

from .base import ScheduleProvider
from ..config import Settings


def build_schedule_provider(settings: Settings) -> ScheduleProvider:
    name = (settings.schedule_provider or "dtek_krem_bridge").strip().lower()
    if name == "dtek_krem_bridge":
        from .dtek_krem_bridge import DtekKremBridgeProvider
        return DtekKremBridgeProvider(settings)
    raise ValueError(f"Невідоме SCHEDULE_PROVIDER: {name!r}")
