import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from hypothesis import example, given
from hypothesis import strategies as st

from checkout_app.domain.money import Money, Percent
from checkout_app.domain.order import Order, OrderLine
from checkout_app.domain.pricing import FREE_DELIVERY_THRESHOLD
from checkout_app.domain.promotion import Promotion

NOW = datetime(2026, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class Case:
    lines: list[OrderLine]
    promotion: Promotion | None


def promotion(*, percent: int, max_discount: int, min_subtotal: int = 0) -> Promotion:
    return Promotion(
        code="SALE",
        percent=Percent(percent),
        min_subtotal=Money(min_subtotal),
        max_discount=Money(max_discount),
        valid_until=NOW + timedelta(days=1),
        max_uses=1,
        used_count=0,
    )


prices = st.integers(290_000, 310_000) | st.integers(1, 1_000_000)


@st.composite
def cases(draw: st.DrawFn) -> Case:
    raw_lines = draw(
        st.lists(
            st.tuples(prices, st.integers(1, 10)),
            min_size=1,
            max_size=5,
        )
    )
    lines = [OrderLine(f"SKU-{i}", Money(price), quantity) for i, (price, quantity) in enumerate(raw_lines)]
    if not draw(st.booleans()):
        return Case(lines, None)

    subtotal = sum(price * quantity for price, quantity in raw_lines)
    return Case(
        lines,
        promotion(
            percent=draw(st.integers(1, 100)),
            max_discount=draw(st.integers(0, subtotal * 2)),
            min_subtotal=draw(st.integers(0, subtotal)),
        ),
    )


@given(cases())
@example(Case([OrderLine("SKU-0", Money(300_000), 1)], None))
@example(Case([OrderLine("SKU-0", Money(330_000), 1)], promotion(percent=10, max_discount=30_000)))
@example(Case([OrderLine("SKU-0", Money(300_000), 1)], promotion(percent=1, max_discount=1)))
def test_pricing_invariants(case: Case) -> None:
    order = Order.place(
        order_id=uuid.uuid4(),
        customer_id=uuid.uuid4(),
        email="buyer@example.com",
        lines=case.lines,
        promotion=case.promotion,
        promo_already_used=False,
        now=NOW,
    )

    pricing = order.pricing
    subtotal, discount = pricing.subtotal.kopecks, pricing.discount.kopecks
    delivery_fee, total = pricing.delivery_fee.kopecks, pricing.total.kopecks
    max_discount = case.promotion.max_discount.kopecks if case.promotion is not None else 0

    assert subtotal == sum(line.unit_price.kopecks * line.quantity for line in case.lines)
    assert total == subtotal - discount + delivery_fee
    assert 0 <= discount <= min(subtotal, max_discount)
    assert (delivery_fee == 0) == (subtotal - discount >= FREE_DELIVERY_THRESHOLD.kopecks)
