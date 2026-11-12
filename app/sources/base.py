"""Єдиний інтерфейс джерела даних інвертора."""
from __future__ import annotations

import abc

from ..models import InverterSnapshot


class InverterSource(abc.ABC):
    """Будь-яке джерело даних реалізує fetch(), що повертає InverterSnapshot.

    Реалізація має сама обробляти автентифікацію/оновлення токена і кидати
    виняток у разі помилки звʼязку — поллер позначить джерело як offline.
    """

    name: str = "base"

    @abc.abstractmethod
    async def fetch(self) -> InverterSnapshot:
        ...

    async def aclose(self) -> None:
        """Закрити мережеві ресурси (необов'язково)."""
        return None
