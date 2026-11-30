import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from checkout_app.domain.errors import OrderNotCancellableError, PromoExpiredError
from checkout_app.domain.money import Money, Percent
from checkout_app.domain.order import (
    CANCELLATION_WINDOW,
    CANCELLATION_WINDOW_MINUTES_VALUE,
    Order,
    OrderLine,
    OrderPlaced,
    OrderStatus,
)
from checkout_app.domain.pricing import DELIVERY_FEE
from checkout_app.domain.promotion import Promotion

NOW = datetime(2026, 1, 1, tzinfo=UTC)
LINES = [OrderLine(sku=f"SKU{i + 1}", unit_price=Money(1000), quantity=1) for i in range(3)]


def _place_order(**overrides: Any) -> Order:
    params: dict[str, Any] = {
        "order_id": uuid.uuid4(),
        "customer_id": uuid.uuid4(),
        "email": "test@mail.com",
        "lines": LINES,
        "promotion": None,
        "promo_already_used": False,
        "now": NOW,
    }
    return Order.place(**(params | overrides))


def _promotion(**overrides: Any) -> Promotion:
    params: dict[str, Any] = {
        "code": "SALE10",
        "percent": Percent(10),
        "min_subtotal": Money(0),
        "max_discount": Money(100_000),
        "valid_until": NOW + timedelta(days=1),
        "max_uses": 5,
        "used_count": 0,
    }
    return Promotion(**(params | overrides))


def test_place_order():
    input_order_id = uuid.uuid4()
    order = _place_order(order_id=input_order_id)

    assert order.id == input_order_id
    assert order.status == OrderStatus.CREATED
    assert order.created_at == NOW
    assert order.promo_code is None
    assert order.pricing.subtotal == Money(3000)
    assert order.pricing.discount == Money.zero()
    assert order.pricing.total == Money(3000) + DELIVERY_FEE

    events = order.pull_events()
    assert events == [OrderPlaced(order_id=order.id, email=order.email, total=order.pricing.total)]
    assert order.pull_events() == []


def test_place_order__with_promotion():
    lines = [
        OrderLine(sku="SKU1", unit_price=Money(100_000), quantity=2),
        OrderLine(sku="SKU2", unit_price=Money(30_000), quantity=4),
    ]
    order = _place_order(lines=lines, promotion=_promotion())

    assert order.promo_code == "SALE10"
    assert order.pricing.subtotal == Money(320_000)
    assert order.pricing.discount == Money(32_000)
    assert order.pricing.delivery_fee == DELIVERY_FEE  # 288000 после скидки, порог считается после скидки
    [event] = order.pull_events()
    assert event.total == Money(320_000 - 32_000) + DELIVERY_FEE


def test_place_order__promotion_rejected():
    with pytest.raises(PromoExpiredError):
        _place_order(promotion=_promotion(valid_until=NOW))


def test_place_order__without_lines():
    with pytest.raises(ValueError, match="Order must have at least one line"):
        _place_order(lines=[])


def test_cancel_order():
    order = _place_order()
    canceled_at = NOW + CANCELLATION_WINDOW

    order.cancel(now=canceled_at)

    assert order.status == OrderStatus.CANCELLED
    assert order.cancelled_at == canceled_at


def test_cancel_order__out_of_cancellation_window():
    order = _place_order()
    canceled_at = NOW + timedelta(minutes=CANCELLATION_WINDOW_MINUTES_VALUE, microseconds=1)

    with pytest.raises(OrderNotCancellableError) as err:
        order.cancel(now=canceled_at)

    assert order.status == OrderStatus.CREATED
    assert order.cancelled_at is None
    assert err.value.order_id == order.id
    assert err.value.reason == f"Cancellation window of {CANCELLATION_WINDOW_MINUTES_VALUE} minutes has passed"


def test_cancel_order__try_for_cancelled_order():
    order = _place_order()
    first_canceled_at = NOW + timedelta(microseconds=1)
    order.cancel(now=first_canceled_at)

    with pytest.raises(OrderNotCancellableError) as err:
        order.cancel(now=NOW + timedelta(seconds=1))

    assert order.status == OrderStatus.CANCELLED
    assert order.cancelled_at == first_canceled_at
    assert err.value.order_id == order.id
    assert err.value.reason == "Order is already cancelled"


def test_order_equality_by_id():
    order_id = uuid.uuid4()
    order = _place_order(order_id=order_id, email="a@mail.com")
    same_id_other_data = _place_order(order_id=order_id, email="b@mail.com", now=NOW + timedelta(days=1))

    assert order == same_id_other_data
    assert hash(order) == hash(same_id_other_data)
    assert order != _place_order(email="a@mail.com")
