"""Промо-бюджет не зависит от default_transaction_isolation базы.

На REPEATABLE READ блокировка в spend_promo не спасает: сумма трат читается по снимку, сделанному до ожидания.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from pgperf_app import inventory
from pgperf_tests.conftest import warm_pool

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture(params=["repeatable read", "serializable"])
async def strict_engine(database_url: str, request: pytest.FixtureRequest) -> AsyncIterator[AsyncEngine]:
    """Соединения, у которых уровень изоляции по умолчанию изменён, как если бы его сменили в настройках базы."""
    engine = create_async_engine(
        database_url,
        pool_size=30,
        max_overflow=0,
        connect_args={"server_settings": {"default_transaction_isolation": request.param}},
    )
    try:
        async with engine.connect() as conn:
            assert (await conn.execute(text("SHOW transaction_isolation"))).scalar_one() == request.param
        yield engine
    finally:
        await engine.dispose()


async def test_promo_budget_holds_under_any_default_isolation(strict_engine: AsyncEngine) -> None:
    async with strict_engine.begin() as conn:
        seller_id = (
            await conn.execute(text("INSERT INTO sellers (name, region) VALUES ('promo', 'msk') RETURNING id"))
        ).scalar_one()
        await conn.execute(
            text("INSERT INTO promo_budgets (seller_id, budget_kopecks) VALUES (:s, 1000)"), {"s": seller_id}
        )
    await warm_pool(strict_engine, 30)

    results = await asyncio.gather(
        *(inventory.spend_promo(strict_engine, seller_id, uuid.uuid4().int % 10**15, 100) for _ in range(30)),
        return_exceptions=True,
    )

    unexpected = [r for r in results if r is not None and not isinstance(r, inventory.PromoBudgetExceededError)]
    assert unexpected == []
    assert sum(r is None for r in results) == 10
    async with strict_engine.connect() as conn:
        spent = await conn.execute(
            text("SELECT sum(amount_kopecks) FROM promo_spends WHERE seller_id = :s"), {"s": seller_id}
        )
        assert spent.scalar_one() == 1000
