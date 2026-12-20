"""Приёмочные тесты сервиса поверх PostgreSQL (часть 2)."""

import asyncio
import uuid
from datetime import timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from loyalty_app.domain import Allocation, InsufficientPointsError
from loyalty_app.service import LoyaltyService
from loyalty_tests.clocks import FakeClock, TickingClock

pytestmark = pytest.mark.asyncio


async def test_operations_are_persisted(service: LoyaltyService, engine: AsyncEngine, clock: FakeClock) -> None:
    customer = uuid.uuid4()
    await service.accrue(customer, operation_id="a1", points=100)
    await service.spend(customer, operation_id="s1", points=30)

    fresh = LoyaltyService(engine, clock)  # новый экземпляр — состояние берётся из БД

    assert await fresh.balance(customer) == 70
    assert await fresh.spend(customer, operation_id="s1", points=30) == [Allocation("a1", 30)]
    assert await fresh.balance(customer) == 70


async def test_unknown_customer_has_zero_balance(service: LoyaltyService) -> None:
    assert await service.balance(uuid.uuid4()) == 0


async def test_points_expire_with_time(service: LoyaltyService, clock: FakeClock) -> None:
    customer = uuid.uuid4()
    await service.accrue(customer, operation_id="a1", points=100, ttl_days=10)

    clock.advance(timedelta(days=10))

    assert await service.balance(customer) == 0


async def test_failed_operation_saves_nothing(service: LoyaltyService) -> None:
    customer = uuid.uuid4()
    await service.accrue(customer, operation_id="a1", points=100)

    with pytest.raises(InsufficientPointsError):
        await service.spend(customer, operation_id="s1", points=101)

    assert await service.balance(customer) == 100
    assert await service.spend(customer, operation_id="s1", points=100) == [Allocation("a1", 100)]


async def test_refund_through_service(service: LoyaltyService, clock: FakeClock) -> None:
    customer = uuid.uuid4()
    await service.accrue(customer, operation_id="a1", points=100)
    await service.spend(customer, operation_id="s1", points=40)
    clock.advance(timedelta(days=1))

    assert await service.refund(customer, operation_id="r1", spend_operation_id="s1") == 40
    assert await service.balance(customer) == 100


async def test_concurrent_spends_never_overdraw(engine: AsyncEngine) -> None:
    # Часы идут вперёд при каждом вызове — как настоящие, но детерминированно
    service = LoyaltyService(engine, TickingClock())
    customer = uuid.uuid4()
    await service.accrue(customer, operation_id="a1", points=100)

    results = await asyncio.gather(
        *(service.spend(customer, operation_id=f"s{i}", points=10) for i in range(20)),
        return_exceptions=True,
    )

    succeeded = [r for r in results if isinstance(r, list)]
    rejected = [r for r in results if isinstance(r, InsufficientPointsError)]
    assert (len(succeeded), len(rejected)) == (10, 10), [type(r).__name__ for r in results]
    assert await service.balance(customer) == 0


async def test_concurrent_first_operations_create_one_account(engine: AsyncEngine) -> None:
    service = LoyaltyService(engine, TickingClock())
    customer = uuid.uuid4()
    # Прогреваем пул: иначе первая операция успевает закоммитить, пока остальные ещё открывают соединения,
    # и гонки при создании счёта просто не случается
    await asyncio.gather(*(service.balance(uuid.uuid4()) for _ in range(5)))

    await asyncio.gather(*(service.accrue(customer, operation_id=f"a{i}", points=10) for i in range(10)))

    assert await service.balance(customer) == 100


async def test_concurrent_replays_are_applied_once(engine: AsyncEngine) -> None:
    service = LoyaltyService(engine, TickingClock())
    customer = uuid.uuid4()
    await service.accrue(customer, operation_id="a1", points=100)

    results = await asyncio.gather(*(service.spend(customer, operation_id="s1", points=30) for _ in range(10)))

    assert all(result == [Allocation("a1", 30)] for result in results)
    assert await service.balance(customer) == 70
