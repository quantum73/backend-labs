"""
Конкурентный резерв для каждой стратегии из RESERVE_STRATEGIES.
Приёмочные тесты проверяют только `inventory.reserve`. `naive` обязан падать: так видно, что тест ловит lost update.
"""

import asyncio
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from pgperf_app import inventory
from pgperf_tests.conftest import warm_pool

pytestmark = pytest.mark.asyncio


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


LOST_UPDATE = pytest.mark.xfail(strict=True, raises=AssertionError, reason="naive: lost update")

STRATEGIES = [
    pytest.param(reserve, id=name, marks=[LOST_UPDATE] if name == "naive" else [])
    for name, reserve in inventory.RESERVE_STRATEGIES.items()
]


@pytest.mark.parametrize("reserve", STRATEGIES)
async def test_concurrent_reserves_never_oversell(engine: AsyncEngine, reserve: inventory.ReserveFn) -> None:
    stock, tasks = 20, 30
    stock_id = await _new_stock(engine, stock)
    await warm_pool(engine, tasks)

    results = await asyncio.gather(
        *(reserve(engine, stock_id, 1) for _ in range(tasks)),
        return_exceptions=True,
    )
    # Не assert: у naive его принял бы xfail, и ошибка базы сошла бы за lost update.
    for result in results:
        if isinstance(result, BaseException) and not isinstance(result, inventory.OutOfStockError):
            raise result

    succeeded = [r for r in results if isinstance(r, int)]
    assert len(succeeded) == stock
    assert sorted(succeeded) == list(range(stock))
    assert await _quantity(engine, stock_id) == 0


@pytest.mark.parametrize("name", inventory.RESERVE_STRATEGIES)
async def test_reserve_more_than_available_changes_nothing(engine: AsyncEngine, name: str) -> None:
    stock_id = await _new_stock(engine, 2)

    with pytest.raises(inventory.OutOfStockError):
        await inventory.RESERVE_STRATEGIES[name](engine, stock_id, 3)

    assert await _quantity(engine, stock_id) == 2
