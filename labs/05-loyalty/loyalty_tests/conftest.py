"""Общие фикстуры лабы 5. Приёмочные тесты из loyalty_tests/acceptance/ — эталон, их не меняем.

Контракт, на который опираются тесты (реализуешь ты):
- loyalty_app.domain: Account, Allocation, ошибки (см. lab.md, часть 1);
- loyalty_app.db.metadata — таблицы SQLAlchemy;
- loyalty_app.service.LoyaltyService(engine, clock) — сценарии поверх PostgreSQL (часть 2).

PostgreSQL: по умолчанию testcontainers (нужен Docker), либо LOYALTY_TEST_DATABASE_URL
(например, PostgreSQL из compose.yaml: postgresql+asyncpg://loyalty:loyalty@localhost:5435/loyalty).
"""

import os
from collections.abc import AsyncIterator, Iterator
from typing import TYPE_CHECKING

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from loyalty_tests.clocks import FakeClock

if TYPE_CHECKING:
    from loyalty_app.service import LoyaltyService


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    if url := os.environ.get("LOYALTY_TEST_DATABASE_URL"):
        yield url
        return

    from testcontainers.community.postgres import PostgresContainer  # noqa: PLC0415 — нужен только без внешней БД

    with PostgresContainer("postgres:18-alpine", driver="asyncpg") as pg:
        yield pg.get_connection_url()


@pytest_asyncio.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    from loyalty_app.db import metadata  # noqa: PLC0415 — ленивый импорт: до части 2 модуля ещё нет

    engine = create_async_engine(database_url)
    async with engine.begin() as conn:
        await conn.run_sync(metadata.create_all)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def service(engine: AsyncEngine, clock: FakeClock) -> LoyaltyService:
    from loyalty_app.service import LoyaltyService  # noqa: PLC0415

    return LoyaltyService(engine, clock)
