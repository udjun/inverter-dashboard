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


def build_schedule2_provider(settings: Settings) -> ScheduleProvider:
    """Другий графік (інша адреса/оператор). Поки підтримується yasno_kyiv_bridge."""
    name = (settings.schedule2_provider or "yasno_kyiv_bridge").strip().lower()
    if name == "yasno_kyiv_bridge":
        from .yasno_kyiv_bridge import YasnoKyivBridgeProvider
        return YasnoKyivBridgeProvider(
            url=settings.schedule2_url,
            queue=settings.schedule2_queue,
            region=settings.schedule2_region,
            timezone_name=settings.timezone,
            refresh_seconds=settings.schedule2_refresh_seconds,
            max_age_hours=settings.schedule2_max_age_hours,
        )
    if name == "dtek_krem_bridge":
        # На випадок, якщо друга адреса теж у Київській області.
        from .dtek_krem_bridge import DtekKremBridgeProvider
        return DtekKremBridgeProvider(settings)
    raise ValueError(f"Невідоме SCHEDULE2_PROVIDER: {name!r}")
