import pytest

from checkout_app.domain.money import Money
from checkout_app.domain.pricing import DELIVERY_FEE, ZERO_DELIVERY_FEE, Pricing


@pytest.mark.parametrize(
    ("subtotal", "discount", "expected_delivery_fee", "expected_total"),
    [
        (Money(299999), Money.zero(), DELIVERY_FEE, Money(329899)),
        (Money(300000), Money.zero(), ZERO_DELIVERY_FEE, Money(300000)),
        (Money(320000), Money(32000), DELIVERY_FEE, Money(317900)),
        (Money(330000), Money(30000), ZERO_DELIVERY_FEE, Money(300000)),
    ],
)
def test_pricing(subtotal: Money, discount: Money, expected_delivery_fee: Money, expected_total: Money):
    pricing = Pricing.calculate(subtotal=subtotal, discount=discount)
    assert pricing.delivery_fee == expected_delivery_fee
    assert pricing.total == expected_total
