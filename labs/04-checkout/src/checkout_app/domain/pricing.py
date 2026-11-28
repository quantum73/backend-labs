from dataclasses import dataclass

from checkout_app.domain.money import Money

FREE_DELIVERY_THRESHOLD = Money(300000)
DELIVERY_FEE = Money(29900)
ZERO_DELIVERY_FEE = Money.zero()


@dataclass(frozen=True, slots=True)
class Pricing:
    subtotal: Money
    discount: Money
    delivery_fee: Money

    @property
    def total(self) -> Money:
        return self.subtotal - self.discount + self.delivery_fee

    @classmethod
    def calculate(cls, subtotal: Money, discount: Money) -> Pricing:
        delivery_fee = DELIVERY_FEE if subtotal - discount < FREE_DELIVERY_THRESHOLD else ZERO_DELIVERY_FEE
        return Pricing(subtotal=subtotal, discount=discount, delivery_fee=delivery_fee)
