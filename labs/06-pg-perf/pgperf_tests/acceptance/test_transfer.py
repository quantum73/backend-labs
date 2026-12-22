"""Часть 4: перемещение остатка между складами без взаимных блокировок.

До части 4 пропускаются: на стартовом коде встречные перемещения ловят deadlock. Запуск — PGPERF_PART4=1.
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
    pytest.mark.skipif(not os.environ.get("PGPERF_PART4"), reason="часть 4: PGPERF_PART4=1"),
]


async def _two_warehouses(engine: AsyncEngine, a: int, b: int) -> tuple[int, int]:
    sku = f"sku-{uuid.uuid4()}"
    async with engine.begin() as conn:
        rows = await conn.execute(
            text("INSERT INTO stock (sku, warehouse, quantity) VALUES (:sku, 'w1', :a), (:sku, 'w2', :b) RETURNING id"),
            {"sku": sku, "a": a, "b": b},
        )
        first, second = rows.scalars().all()
        return first, second


async def _quantities(engine: AsyncEngine, *ids: int) -> list[int]:
    async with engine.connect() as conn:
        return [
            (await conn.execute(text("SELECT quantity FROM stock WHERE id = :id"), {"id": i})).scalar_one() for i in ids
        ]


async def test_transfer_moves_quantity(engine: AsyncEngine) -> None:
    a, b = await _two_warehouses(engine, 10, 0)

    await inventory.transfer(engine, a, b, 4)

    assert await _quantities(engine, a, b) == [6, 4]


async def test_transfer_without_enough_stock_changes_nothing(engine: AsyncEngine) -> None:
    a, b = await _two_warehouses(engine, 3, 5)

    with pytest.raises(inventory.OutOfStockError):
        await inventory.transfer(engine, a, b, 4)

    assert await _quantities(engine, a, b) == [3, 5]


async def test_opposite_concurrent_transfers_do_not_deadlock(engine: AsyncEngine) -> None:
    a, b = await _two_warehouses(engine, 100, 100)
    await warm_pool(engine, 40)

    results = await asyncio.gather(
        *(inventory.transfer(engine, a, b, 1) for _ in range(20)),
        *(inventory.transfer(engine, b, a, 1) for _ in range(20)),
        return_exceptions=True,
    )

    assert [r for r in results if r is not None] == []
    assert await _quantities(engine, a, b) == [100, 100]
