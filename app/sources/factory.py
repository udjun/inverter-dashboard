"""Вибір джерела даних за значенням DATA_SOURCE у .env."""
from __future__ import annotations

from .base import InverterSource
from ..config import Settings


def build_source(settings: Settings) -> InverterSource:
    name = (settings.data_source or "demo").strip().lower()
    if name == "demo":
        from .demo import DemoSource
        return DemoSource(settings)
    if name == "deye_account":
        from .deye_account import DeyeAccountSource
        return DeyeAccountSource(settings)
    if name == "deye_openapi":
        from .deye_openapi import DeyeOpenApiSource
        return DeyeOpenApiSource(settings)
    if name == "deye_local":
        from .deye_local import DeyeLocalSource
        return DeyeLocalSource(settings)
    raise ValueError(
        f"Невідоме DATA_SOURCE: {name!r} (demo|deye_account|deye_openapi|deye_local)")
