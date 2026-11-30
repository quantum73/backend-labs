import uuid
from datetime import UTC, datetime

from checkout_app.domain.money import Money
from checkout_app.domain.order import Order, OrderLine

CREATED_AT = datetime(2026, 1, 1, 12, 0, 0, 123_456, tzinfo=UTC)


def make_order(skus: list[str]) -> Order:
    lines = [OrderLine(sku, Money(10_000 * (i + 1)), i + 1) for i, sku in enumerate(skus)]
    order = Order.place(
        order_id=uuid.uuid4(),
        customer_id=uuid.uuid4(),
        email="buyer@example.com",
        lines=lines,
        promotion=None,
        promo_already_used=False,
        now=CREATED_AT,
    )
    order.pull_events()
    return order
