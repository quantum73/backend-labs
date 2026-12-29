"""Применение миграций и перенос данных (часть 3)."""

from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncEngine

from pgscale_app.db import split_statements


async def apply_migration(admin: AsyncEngine, path: Path) -> None:
    """Применить файл миграции по одной команде в autocommit.

    Часть 3: сейчас команда ждёт блокировку сколько угодно и останавливает всех, кто встал за ней в очередь.
    """
    statements = split_statements(path.read_text())  # noqa: ASYNC240 — маленький локальный файл
    async with admin.connect() as conn:
        autocommit = await conn.execution_options(isolation_level="AUTOCOMMIT")
        for statement in statements:
            await autocommit.exec_driver_sql(statement)


async def backfill(admin: AsyncEngine, *, batch_size: int = 10_000, max_lag_bytes: int = 16 * 2**20) -> int:
    """Заполнить новую колонку у старых строк пачками. Возвращает число обновлённых строк.

    Требования — в lab.md, часть 3: короткие транзакции, возобновляемость, пауза при отставании реплики.
    """
    raise NotImplementedError
