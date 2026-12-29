"""Общие фикстуры лабы 6. Приёмочные тесты из pgperf_tests/acceptance/ — эталон, их не меняем.

БД на сессию: схема из sql/schema.sql, маленький детерминированный набор данных, твой sql/indexes.sql.
PostgreSQL: по умолчанию testcontainers (нужен Docker), либо PGPERF_TEST_DATABASE_URL — отдельная пустая база,
НЕ та, где лежат 10M строк: схема пересоздаётся.
"""

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from datetime import datetime

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from pgperf_app import db

SELLERS, CUSTOMERS, ORDERS, DAYS = 30, 300, 30_000, 90

# Заказы с одинаковым created_at: на них ломаются ленты, которые сортируют только по времени.
TIES_AT = tuple(
    datetime.fromisoformat(at)
    for at in ("2026-11-30T12:00:00+00:00", "2026-10-15T08:30:00+00:00", "2026-09-20T18:45:00+00:00")
)
TIES_PER_AT = 40


async def _prepare(url: str) -> None:
    engine = create_async_engine(url)
    try:
        await db.create_schema(engine)
        await db.seed(engine, sellers=SELLERS, customers=CUSTOMERS, orders=ORDERS, days=DAYS)
        async with engine.begin() as conn:
            for at in TIES_AT:
                await conn.execute(
                    text("""
                        INSERT INTO orders (customer_id, seller_id, status, created_at, total_kopecks, delivery_address)
                        SELECT 1 + i % :customers, 1 + i % :sellers, 'paid', :at, 10000 + i, 'addr'
                        FROM generate_series(1, :n) AS i
                    """),
                    {"customers": CUSTOMERS, "sellers": SELLERS, "at": at, "n": TIES_PER_AT},
                )
        await db.apply_indexes(engine)
        await db.vacuum_analyze(engine)
    finally:
        await engine.dispose()


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    if url := os.environ.get("PGPERF_TEST_DATABASE_URL"):
        asyncio.run(_prepare(url))
        yield url
        return

    from testcontainers.community.postgres import PostgresContainer  # noqa: PLC0415 — нужен только без внешней БД

    with PostgresContainer("postgres:18-alpine", driver="asyncpg") as pg:
        url = pg.get_connection_url()
        asyncio.run(_prepare(url))  # свой цикл событий: сессионной фикстуре не нужен loop_scope (теория модуля 5, §7)
        yield url


@pytest_asyncio.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(database_url, pool_size=40, max_overflow=0)
    try:
        yield engine
    finally:
        await engine.dispose()


async def warm_pool(engine: AsyncEngine, size: int) -> None:
    """Открыть `size` соединений заранее: иначе задачи стартуют по очереди и гонка не воспроизводится."""

    async def one() -> None:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT pg_sleep(0.05)"))

    await asyncio.gather(*(one() for _ in range(size)))
