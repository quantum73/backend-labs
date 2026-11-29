import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_serializer

from checkout_app.application.place_order import PlaceOrder
from checkout_app.domain.order import CartItem, Order, OrderStatus

EMAIL_REGEX_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class CheckoutItem(BaseModel):
    sku: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    quantity: int = Field(ge=1, le=10)


class CheckoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: uuid.UUID
    email: Annotated[str, StringConstraints(pattern=EMAIL_REGEX_PATTERN, max_length=254)]
    items: list[CheckoutItem] = Field(min_length=1, max_length=20)
    promo_code: str | None = None

    def to_command(self) -> PlaceOrder:
        return PlaceOrder(
            customer_id=self.customer_id,
            email=self.email,
            items=[CartItem(sku=item.sku, quantity=item.quantity) for item in self.items],
            promo_code=self.promo_code,
        )


class OrderLineOut(BaseModel):
    sku: str
    quantity: int
    unit_price_kopecks: int
    line_total_kopecks: int


class OrderOut(BaseModel):
    id: uuid.UUID
    customer_id: uuid.UUID
    email: str
    status: OrderStatus
    lines: list[OrderLineOut]
    subtotal_kopecks: int
    discount_kopecks: int
    delivery_fee_kopecks: int
    total_kopecks: int
    promo_code: str | None
    created_at: datetime
    cancelled_at: datetime | None

    @field_serializer("created_at", "cancelled_at", when_used="unless-none")
    def serialize_dates(self, value: datetime) -> str:
        return value.isoformat()

    @classmethod
    def from_order(cls, order: Order) -> OrderOut:
        return OrderOut(
            id=order.id,
            customer_id=order.customer_id,
            email=order.email,
            status=order.status,
            lines=[
                OrderLineOut(
                    sku=line.sku,
                    quantity=line.quantity,
                    unit_price_kopecks=line.unit_price.kopecks,
                    line_total_kopecks=line.total.kopecks,
                )
                for line in order.lines
            ],
            subtotal_kopecks=order.pricing.subtotal.kopecks,
            discount_kopecks=order.pricing.discount.kopecks,
            delivery_fee_kopecks=order.pricing.delivery_fee.kopecks,
            total_kopecks=order.pricing.total.kopecks,
            promo_code=order.promo_code,
            created_at=order.created_at,
            cancelled_at=order.cancelled_at,
        )
