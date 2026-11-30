import copy
import json
from uuid import UUID

import pytest

from checkout_app.domain.errors import (
    DomainError,
    InsufficientStockError,
    PromoAlreadyUsedError,
    PromoNotFoundError,
    QuantityLimitExceededError,
    UnknownProductError,
)
from checkout_app.domain.money import Money
from checkout_app.domain.order import OrderLine, OrderPlaced, OrderStatus
from checkout_app.domain.pricing import DELIVERY_FEE
from checkout_tests.unit.application.helpers import CUSTOMER_ID, EMAIL, NOW, PROMO, SKU_A, SKU_B, World
from checkout_tests.unit.fakes import FakeRecordingNotifierCall

pytestmark = pytest.mark.asyncio


async def test_place_order_with_promo_persists_everything() -> None:
    world = World()

    # 2 * 1000 + 1 * 500 = 2500, скидка 10% = 250, после скидки 2250 < 3000 = доставка платная
    order = await world.place([(SKU_A, 2), (SKU_B, 1)], promo_code=" sale10 ")

    stored = world.storage.orders[order.id]
    assert stored.status == OrderStatus.CREATED
    assert stored.created_at == NOW
    assert stored.customer_id == CUSTOMER_ID
    assert stored.promo_code == PROMO
    assert stored.lines == (
        OrderLine(SKU_A, Money(100_000), 2),
        OrderLine(SKU_B, Money(50_000), 1),
    )
    assert stored.pricing.subtotal == Money(250_000)
    assert stored.pricing.discount == Money(25_000)
    assert stored.pricing.total == Money(225_000) + DELIVERY_FEE

    assert world.storage.products[SKU_A].stock == 3
    assert world.storage.products[SKU_B].stock == 0
    assert world.storage.promotions[PROMO].used_count == 1
    assert world.storage.redemptions == {(PROMO, CUSTOMER_ID): order.id}

    assert [call.event for call in world.notifier.sent] == [
        OrderPlaced(order_id=order.id, email=EMAIL, total=stored.pricing.total)
    ]


async def test_place_order_without_promo_touches_no_promotions() -> None:
    world = World()
    promotions_before = copy.deepcopy(world.storage.promotions)

    order = await world.place([(SKU_A, 1)])

    assert world.storage.orders[order.id].promo_code is None
    assert world.storage.promotions == promotions_before
    assert world.storage.redemptions == {}


async def test_same_sku_is_merged_into_one_line() -> None:
    world = World()

    order = await world.place([(SKU_A, 1), (SKU_B, 1), (SKU_A, 2)])

    assert world.storage.orders[order.id].lines == (
        OrderLine(SKU_A, Money(100_000), 3),
        OrderLine(SKU_B, Money(50_000), 1),
    )
    assert world.storage.products[SKU_A].stock == 2


async def test_notification_is_sent_after_commit() -> None:
    world = World()

    order = await world.place([(SKU_A, 1)])

    assert world.notifier.sent == [
        FakeRecordingNotifierCall(
            event=OrderPlaced(order_id=order.id, email=EMAIL, total=order.pricing.total),
            order_committed=True,
        )
    ]


@pytest.mark.parametrize(
    ("items", "promo_code", "expected_error"),
    [
        pytest.param([(SKU_A, 1), ("SKU-NOPE", 1)], None, UnknownProductError, id="unknown-sku"),
        pytest.param([(SKU_A, 1), (SKU_B, 2)], None, InsufficientStockError, id="insufficient-stock"),
        pytest.param([(SKU_A, 1)], "NOPE", PromoNotFoundError, id="promo-not-found"),
        pytest.param([(SKU_A, 6), (SKU_A, 5)], None, QuantityLimitExceededError, id="quantity-limit-after-merge"),
    ],
)
async def test_rejected_order_changes_nothing(
    items: list[tuple[str, int]],
    promo_code: str | None,
    expected_error: type[DomainError],
) -> None:
    world = World()
    before = copy.deepcopy(world.storage)

    with pytest.raises(expected_error):
        await world.place(items, promo_code=promo_code)

    assert world.storage == before
    assert world.notifier.sent == []


async def test_error_carries_data_for_http_detail() -> None:
    world = World()

    with pytest.raises(InsufficientStockError) as err:
        await world.place([(SKU_B, 2)])

    assert (err.value.sku, err.value.requested, err.value.available) == (SKU_B, 2, 1)


async def test_promo_already_used_by_customer() -> None:
    world = World()
    await world.place([(SKU_A, 1)], promo_code=PROMO)
    after_first = copy.deepcopy(world.storage)

    with pytest.raises(PromoAlreadyUsedError):
        await world.place([(SKU_A, 1)], promo_code=PROMO)

    assert world.storage == after_first
    assert len(world.notifier.sent) == 1


async def test_same_promo_for_another_customer_is_allowed() -> None:
    world = World()
    await world.place([(SKU_A, 1)], promo_code=PROMO)

    other = await world.place([(SKU_A, 1)], promo_code=PROMO, customer_id=UUID(int=2_000))

    assert world.storage.promotions[PROMO].used_count == 2
    assert world.storage.redemptions[(PROMO, other.customer_id)] == other.id


async def test_notifier_failure_keeps_order(capsys: pytest.CaptureFixture[str]) -> None:
    world = World()
    world.notifier.fail = True

    order = await world.place([(SKU_A, 1)], promo_code=PROMO)

    assert order.id in world.storage.orders
    assert world.storage.products[SKU_A].stock == 4
    assert world.storage.promotions[PROMO].used_count == 1
    assert world.storage.redemptions[(PROMO, order.customer_id)] == order.id

    events = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    [failure] = [event for event in events if event["event"] == "notification_failed"]
    assert failure["order_id"] == str(order.id)
    assert failure["level"] == "warning"
    assert failure["exception"][0]["exc_type"] == "NotificationError"
