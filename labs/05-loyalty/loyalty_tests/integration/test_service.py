import asyncio
import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from loyalty_app.domain import AlreadyRefundedError, InsufficientPointsError
from loyalty_app.service import LoyaltyService
from loyalty_tests.clocks import TickingClock
from loyalty_tests.integration.helpers import visible_to_other_connection

pytestmark = pytest.mark.asyncio


async def test_service_balance_does_not_create_account(
    engine: AsyncEngine,
    service: LoyaltyService,
    customer_id: uuid.UUID,
) -> None:
    assert await service.balance(customer_id) == 0
    assert not await visible_to_other_connection(engine, customer_id)


async def test_failed_first_operation_does_not_leave_account(
    engine: AsyncEngine,
    service: LoyaltyService,
    customer_id: uuid.UUID,
) -> None:
    with pytest.raises(InsufficientPointsError):
        await service.spend(customer_id, operation_id="s1", points=10)
    assert not await visible_to_other_connection(engine, customer_id)


async def test_concurrent_refunds_of_one_spend_restore_points_once(engine: AsyncEngine, customer_id: uuid.UUID) -> None:
    service = LoyaltyService(engine, TickingClock())
    await service.accrue(customer_id, operation_id="a1", points=100)
    await service.spend(customer_id, operation_id="s1", points=30)
    # Прогреваем пул, иначе возвраты выполняются по очереди и гонки нет
    await asyncio.gather(*(service.balance(uuid.uuid4()) for _ in range(5)))

    results = await asyncio.gather(
        *(service.refund(customer_id, operation_id=f"r{i}", spend_operation_id="s1") for i in range(10)),
        return_exceptions=True,
    )

    restored = [r for r in results if isinstance(r, int)]
    rejected = [r for r in results if isinstance(r, AlreadyRefundedError)]
    assert (restored, len(rejected)) == ([30], 9), [type(r).__name__ for r in results]
    assert await service.balance(customer_id) == 100
