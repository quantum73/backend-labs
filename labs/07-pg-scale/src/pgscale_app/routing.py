"""Выбор узла для чтения (часть 2)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine


class ReadRouter:
    """Читает с реплики, если она доступна и догнала `min_lsn`; иначе — с primary.

    max_wait — сколько секунд максимум ждать реплику: и её ответа, и нужной позиции WAL.
    """

    def __init__(self, primary: AsyncEngine, replica: AsyncEngine, *, max_wait: float = 0.2) -> None:
        self._primary = primary
        self._replica = replica
        self._max_wait = max_wait

    @asynccontextmanager
    async def read(self, min_lsn: str | None = None) -> AsyncIterator[AsyncConnection]:
        """Соединение для чтения. `min_lsn` — позиция из `Written.lsn`, None — свежесть не важна."""
        del min_lsn  # часть 2: сейчас позиция не учитывается, а недоступная реплика — ошибка для клиента
        async with self._replica.connect() as conn:
            yield conn
