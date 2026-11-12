"""Єдиний інтерфейс постачальника графіка відключень."""
from __future__ import annotations

import abc

from ..models import ScheduleResult


class ScheduleProvider(abc.ABC):
    name: str = "base"

    @abc.abstractmethod
    async def fetch(self) -> ScheduleResult:
        ...

    async def aclose(self) -> None:
        return None
