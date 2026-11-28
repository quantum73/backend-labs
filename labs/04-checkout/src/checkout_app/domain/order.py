import enum
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID

from checkout_app.domain.errors import OrderNotCancellableError, QuantityLimitExceededError
from checkout_app.domain.money import Money
from checkout_app.domain.pricing import Pricing
from checkout_app.domain.promotion import Promotion

MAX_CART_ITEM_QUANTITY = 10
CANCELLATION_WINDOW_MINUTES_VALUE = 30
CANCELLATION_WINDOW = timedelta(minutes=CANCELLATION_WINDOW_MINUTES_VALUE)


@dataclass(frozen=True, slots=True)
class CartItem:
    sku: str
    quantity: int


def merge_cart(items: Sequence[CartItem]) -> list[CartItem]:
    merged: dict[str, int] = defaultdict(int)
    for item in items:
        merged[item.sku] += item.quantity

    result = []
    for sku, qty in merged.items():
        if qty > MAX_CART_ITEM_QUANTITY:
            raise QuantityLimitExceededError(sku=sku, quantity=qty, limit=MAX_CART_ITEM_QUANTITY)

        result.append(CartItem(sku=sku, quantity=qty))

    return result


@dataclass(frozen=True, slots=True)
class OrderLine:
    sku: str
    unit_price: Money
    quantity: int

    @property
    def total(self) -> Money:
        return self.unit_price * self.quantity


@dataclass(frozen=True, slots=True)
class OrderPlaced:
    order_id: UUID
    email: str
    total: Money


class OrderStatus(enum.StrEnum):
    CREATED = enum.auto()
    CANCELLED = enum.auto()


@dataclass(eq=False, kw_only=True)
class Order:
    id: UUID
    customer_id: UUID
    email: str
    lines: tuple[OrderLine, ...]
    pricing: Pricing
    promo_code: str | None
    status: OrderStatus
    created_at: datetime
    cancelled_at: datetime | None = None
    version: int = 0
    _events: list[OrderPlaced] = field(default_factory=list, init=False, repr=False)

    @classmethod
    def place(
        cls,
        *,
        order_id: UUID,
        customer_id: UUID,
        email: str,
        lines: Sequence[OrderLine],
        promotion: Promotion | None,
        promo_already_used: bool,
        now: datetime,
    ) -> Order:
        if not lines:
            raise ValueError("Order must have at least one line")

        subtotal = sum((line.total for line in lines), Money.zero())
        discount = (
            promotion.discount_for(subtotal, now=now, already_used_by_customer=promo_already_used)
            if promotion is not None
            else Money.zero()
        )
        order = cls(
            id=order_id,
            customer_id=customer_id,
            email=email,
            lines=tuple(lines),
            pricing=Pricing.calculate(subtotal=subtotal, discount=discount),
            promo_code=promotion.code if promotion is not None else None,
            status=OrderStatus.CREATED,
            created_at=now,
        )
        order._events.append(OrderPlaced(order_id=order.id, email=email, total=order.pricing.total))
        return order

    def cancel(self, *, now: datetime) -> None:
        if self.status is not OrderStatus.CREATED:
            raise OrderNotCancellableError(order_id=self.id, reason="Order is already cancelled")
        if now - self.created_at > CANCELLATION_WINDOW:
            raise OrderNotCancellableError(
                order_id=self.id,
                reason=f"Cancellation window of {CANCELLATION_WINDOW_MINUTES_VALUE} minutes has passed",
            )

        self.status = OrderStatus.CANCELLED
        self.cancelled_at = now

    def pull_events(self) -> list[OrderPlaced]:
        events = self._events.copy()
        self._events.clear()
        return events

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Order) and other.id == self.id

    def __hash__(self) -> int:
        return hash(self.id)
