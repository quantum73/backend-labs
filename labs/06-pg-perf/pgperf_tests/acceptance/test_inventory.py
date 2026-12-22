"""Часть 3: резерв остатка и промо-бюджет под конкурентной нагрузкой.

До части 3 пропускаются: на стартовом коде они падают (в этом и задача). Запуск — PGPERF_PART3=1.
Когда починишь, убери skipif: тесты становятся обычными и идут в CI.
"""

import asyncio
import os
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from pgperf_app import inventory
from pgperf_tests.conftest import warm_pool

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not os.environ.get("PGPERF_PART3"), reason="часть 3: PGPERF_PART3=1"),
]


async def _new_stock(engine: AsyncEngine, quantity: int) -> int:
    async with engine.begin() as conn:
        return (
            await conn.execute(
                text("INSERT INTO stock (sku, warehouse, quantity) VALUES (:sku, 'w1', :q) RETURNING id"),
                {"sku": f"sku-{uuid.uuid4()}", "q": quantity},
            )
        ).scalar_one()


async def _quantity(engine: AsyncEngine, stock_id: int) -> int:
    async with engine.connect() as conn:
        return (await conn.execute(text("SELECT quantity FROM stock WHERE id = :id"), {"id": stock_id})).scalar_one()


async def test_reserve_returns_remaining_quantity(engine: AsyncEngine) -> None:
    stock_id = await _new_stock(engine, 10)

    assert await inventory.reserve(engine, stock_id, 3) == 7
    assert await _quantity(engine, stock_id) == 7


async def test_reserve_more_than_available_changes_nothing(engine: AsyncEngine) -> None:
    stock_id = await _new_stock(engine, 2)

    with pytest.raises(inventory.OutOfStockError):
        await inventory.reserve(engine, stock_id, 3)

    assert await _quantity(engine, stock_id) == 2


@pytest.mark.parametrize(("stock", "qty", "tasks"), [(20, 1, 30), (10, 3, 30)])
async def test_concurrent_reserves_never_oversell(engine: AsyncEngine, stock: int, qty: int, tasks: int) -> None:
    stock_id = await _new_stock(engine, stock)
    await warm_pool(engine, tasks)

    results = await asyncio.gather(
        *(inventory.reserve(engine, stock_id, qty) for _ in range(tasks)), return_exceptions=True
    )

    succeeded = [r for r in results if isinstance(r, int)]
    unexpected = [r for r in results if not isinstance(r, int | inventory.OutOfStockError)]
    assert unexpected == []
    assert len(succeeded) == stock // qty
    assert await _quantity(engine, stock_id) == stock % qty
    assert sorted(succeeded) == list(range(stock % qty, stock, qty))  # каждый резерв видел свой остаток


async def _new_budget(engine: AsyncEngine, budget: int) -> int:
    async with engine.begin() as conn:
        seller_id = (
            await conn.execute(text("INSERT INTO sellers (name, region) VALUES ('promo', 'msk') RETURNING id"))
        ).scalar_one()
        await conn.execute(
            text("INSERT INTO promo_budgets (seller_id, budget_kopecks) VALUES (:s, :b)"), {"s": seller_id, "b": budget}
        )
        return seller_id


async def _spent(engine: AsyncEngine, seller_id: int) -> int:
    async with engine.connect() as conn:
        return (
            await conn.execute(
                text("SELECT coalesce(sum(amount_kopecks), 0) FROM promo_spends WHERE seller_id = :s"), {"s": seller_id}
            )
        ).scalar_one()


async def test_promo_spend_within_budget(engine: AsyncEngine) -> None:
    seller_id = await _new_budget(engine, 1_000)

    await inventory.spend_promo(engine, seller_id, order_id=hash(uuid.uuid4()) % 10**12, amount_kopecks=600)
    with pytest.raises(inventory.PromoBudgetExceededError):
        await inventory.spend_promo(engine, seller_id, order_id=hash(uuid.uuid4()) % 10**12, amount_kopecks=500)

    assert await _spent(engine, seller_id) == 600


async def test_concurrent_promo_spends_never_exceed_budget(engine: AsyncEngine) -> None:
    seller_id = await _new_budget(engine, 1_000)
    await warm_pool(engine, 30)
    order_ids = [uuid.uuid4().int % 10**15 for _ in range(30)]

    results = await asyncio.gather(
        *(inventory.spend_promo(engine, seller_id, order_id=o, amount_kopecks=100) for o in order_ids),
        return_exceptions=True,
    )

    unexpected = [r for r in results if r is not None and not isinstance(r, inventory.PromoBudgetExceededError)]
    assert unexpected == []
    assert sum(r is None for r in results) == 10
    assert await _spent(engine, seller_id) == 1_000


async def test_promo_spends_of_different_sellers_are_independent(engine: AsyncEngine) -> None:
    sellers = [await _new_budget(engine, 300) for _ in range(5)]
    await warm_pool(engine, 30)

    results = await asyncio.gather(
        *(
            inventory.spend_promo(engine, s, order_id=uuid.uuid4().int % 10**15, amount_kopecks=100)
            for s in sellers
            for _ in range(6)
        ),
        return_exceptions=True,
    )

    assert sum(r is None for r in results) == 15
    assert [await _spent(engine, s) for s in sellers] == [300] * 5
