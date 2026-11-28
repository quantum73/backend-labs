import datetime
from dataclasses import dataclass

from checkout_app.domain.errors import (
    PromoAlreadyUsedError,
    PromoExhaustedError,
    PromoExpiredError,
    PromoMinSubtotalError,
)
from checkout_app.domain.money import Money, Percent


def normalize_code(code: str) -> str:
    return code.strip().upper()


@dataclass(frozen=True, slots=True, kw_only=True)
class Promotion:
    code: str
    percent: Percent
    min_subtotal: Money
    max_discount: Money
    valid_until: datetime.datetime
    max_uses: int
    used_count: int

    def discount_for(self, subtotal: Money, *, now: datetime.datetime, already_used_by_customer: bool) -> Money:
        if self.valid_until <= now:
            raise PromoExpiredError(code=self.code)
        if subtotal < self.min_subtotal:
            raise PromoMinSubtotalError(code=self.code, min_subtotal_kopecks=self.min_subtotal.kopecks)
        if already_used_by_customer:
            raise PromoAlreadyUsedError(code=self.code)
        if self.used_count >= self.max_uses:
            raise PromoExhaustedError(code=self.code)

        return min(self.percent.of(subtotal), self.max_discount)
