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


async def _version(engine: AsyncEngine, stock_id: int) -> int:
    async with engine.connect() as conn:
        return (await conn.execute(text("SELECT version FROM stock WHERE id = :id"), {"id": stock_id})).scalar_one()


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


@pytest.mark.parametrize("reserve", STRATEGIES)
async def test_optimistic_reserve_notices_other_strategies(engine: AsyncEngine, reserve: inventory.ReserveFn) -> None:
    """optimistic видит чужую запись только по version: её должны увеличивать все, кто меняет остаток."""
    stock, tasks = 20, 30
    stock_id = await _new_stock(engine, stock)
    await warm_pool(engine, tasks)

    results = await asyncio.gather(
        *((reserve if i % 2 else inventory.reserve_optimistic)(engine, stock_id, 1) for i in range(tasks)),
        return_exceptions=True,
    )
    for result in results:
        if isinstance(result, BaseException) and not isinstance(result, inventory.OutOfStockError):
            raise result

    assert sorted(r for r in results if isinstance(r, int)) == list(range(stock))
    assert await _quantity(engine, stock_id) == 0


@pytest.mark.parametrize("name", inventory.RESERVE_STRATEGIES)
async def test_reserve_increments_version(engine: AsyncEngine, name: str) -> None:
    stock_id = await _new_stock(engine, 5)

    await inventory.RESERVE_STRATEGIES[name](engine, stock_id, 1)

    assert await _version(engine, stock_id) == 1


async def test_transfer_increments_version_of_both_stocks(engine: AsyncEngine) -> None:
    source, target = await _new_stock(engine, 5), await _new_stock(engine, 0)

    await inventory.transfer(engine, source, target, 2)

    assert [await _quantity(engine, i) for i in (source, target)] == [3, 2]
    assert [await _version(engine, i) for i in (source, target)] == [1, 1]


async def test_transfer_between_stocks_with_gap_in_ids(engine: AsyncEngine) -> None:
    source, removed, target = [await _new_stock(engine, quantity) for quantity in (5, 7, 0)]
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM stock WHERE id = :id"), {"id": removed})

    await inventory.transfer(engine, source, target, 2)
    await inventory.transfer(engine, target, source, 1)

    assert [await _quantity(engine, i) for i in (source, target)] == [4, 1]


@pytest.mark.parametrize("missing", ["source", "target"])
async def test_transfer_with_missing_stock_changes_nothing(engine: AsyncEngine, missing: str) -> None:
    existing, absent = await _new_stock(engine, 5), -1
    source, target = (absent, existing) if missing == "source" else (existing, absent)

    with pytest.raises(inventory.StockNotFoundError) as exc:
        await inventory.transfer(engine, source, target, 2)

    assert exc.value.stock_id == absent
    assert await _quantity(engine, existing) == 5


@pytest.mark.parametrize("qty", [0, -5])
@pytest.mark.parametrize("reserve", inventory.RESERVE_STRATEGIES.values(), ids=inventory.RESERVE_STRATEGIES.keys())
async def test_reserve_rejects_non_positive_quantity(
    engine: AsyncEngine, reserve: inventory.ReserveFn, qty: int
) -> None:
    stock_id = await _new_stock(engine, 10)

    with pytest.raises(ValueError, match="qty must be at least 1"):
        await reserve(engine, stock_id, qty)

    assert (await _quantity(engine, stock_id), await _version(engine, stock_id)) == (10, 0)


@pytest.mark.parametrize("qty", [0, -5])
async def test_transfer_rejects_non_positive_quantity(engine: AsyncEngine, qty: int) -> None:
    source, target = await _new_stock(engine, 10), await _new_stock(engine, 10)

    with pytest.raises(ValueError, match="qty must be at least 1"):
        await inventory.transfer(engine, source, target, qty)

    assert [await _quantity(engine, i) for i in (source, target)] == [10, 10]
    assert [await _version(engine, i) for i in (source, target)] == [0, 0]
