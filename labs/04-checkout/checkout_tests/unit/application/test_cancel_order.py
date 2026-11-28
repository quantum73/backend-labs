import copy
from datetime import timedelta
from uuid import UUID

import pytest

from checkout_app.application.errors import OrderNotFoundError
from checkout_app.domain.errors import OrderNotCancellableError
from checkout_app.domain.order import OrderStatus
from checkout_tests.unit.application.helpers import PROMO, SKU_A, SKU_B, World

pytestmark = pytest.mark.asyncio


async def test_cancel_returns_stock_and_promo() -> None:
    world = World()
    order = await world.place([(SKU_A, 2), (SKU_B, 1)], promo_code=PROMO)
    world.clock.advance(timedelta(minutes=10))

    cancelled = await world.cancel(order.id)

    stored = world.storage.orders[order.id]
    assert stored.status == OrderStatus.CANCELLED
    assert stored.cancelled_at == world.clock.now()
    assert cancelled.status == OrderStatus.CANCELLED
    assert world.storage.products[SKU_A].stock == 5
    assert world.storage.products[SKU_B].stock == 1
    assert world.storage.promotions[PROMO].used_count == 0
    assert world.storage.redemptions == {}


async def test_cancel_at_window_edge_is_allowed() -> None:
    world = World()
    order = await world.place([(SKU_A, 1)])
    world.clock.advance(timedelta(minutes=30))

    await world.cancel(order.id)

    assert world.storage.orders[order.id].status == OrderStatus.CANCELLED


async def test_cancel_after_31_minutes_changes_nothing() -> None:
    world = World()
    order = await world.place([(SKU_A, 1)], promo_code=PROMO)
    world.clock.advance(timedelta(minutes=31))
    before = copy.deepcopy(world.storage)

    with pytest.raises(OrderNotCancellableError, match="Cancellation window"):
        await world.cancel(order.id)

    assert world.storage == before
    assert world.storage.orders[order.id].status == OrderStatus.CREATED


async def test_second_cancel_fails_and_returns_stock_once() -> None:
    world = World()
    order = await world.place([(SKU_A, 2)], promo_code=PROMO)
    await world.cancel(order.id)

    with pytest.raises(OrderNotCancellableError, match="already cancelled"):
        await world.cancel(order.id)

    assert world.storage.products[SKU_A].stock == 5
    assert world.storage.promotions[PROMO].used_count == 0


async def test_cancel_unknown_order() -> None:
    world = World()
    order_id = UUID(int=404)

    with pytest.raises(OrderNotFoundError) as err:
        await world.cancel(order_id)

    assert err.value.order_id == order_id


async def test_get_order_returns_stored_state() -> None:
    world = World()
    order = await world.place([(SKU_A, 1)], promo_code=PROMO)
    await world.cancel(order.id)

    loaded = await world.get(order.id)

    assert loaded == order
    assert loaded.status == OrderStatus.CANCELLED
    assert loaded.pricing == order.pricing


async def test_get_unknown_order() -> None:
    world = World()
    order_id = UUID(int=404)

    with pytest.raises(OrderNotFoundError) as err:
        await world.get(order_id)

    assert err.value.order_id == order_id
