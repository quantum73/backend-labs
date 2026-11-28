"""
Так сервис оформления заказов выглядит сегодня. Он работает и приносит деньги, но каждое изменение в нём
страшно делать: правила цен, SQL, HTTP и вызов внешнего сервиса перемешаны в одном обработчике.

В лабе этот файл не улучшают по кусочку, а заменяют слоями под защитой характеризационных тестов.
"""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    MetaData,
    RowMapping,
    Table,
    Text,
    Uuid,
    text,
)
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from checkout_app.domain.catalog import Product
from checkout_app.domain.errors import (
    PromoNotFoundError,
    UnknownProductError,
)
from checkout_app.domain.money import Money, Percent
from checkout_app.domain.order import CartItem, Order, OrderLine, OrderStatus, merge_cart
from checkout_app.domain.pricing import Pricing
from checkout_app.domain.promotion import Promotion, normalize_code
from checkout_app.entrypoints.http.errors import problem

metadata = MetaData()

products = Table(
    "products",
    metadata,
    Column("sku", Text, primary_key=True),
    Column("name", Text, nullable=False),
    Column("price_kopecks", BigInteger, nullable=False),
    Column("stock", Integer, nullable=False),
)

promo_codes = Table(
    "promo_codes",
    metadata,
    Column("code", Text, primary_key=True),
    Column("percent_off", Integer, nullable=False),
    Column("min_subtotal_kopecks", BigInteger, nullable=False),
    Column("max_discount_kopecks", BigInteger, nullable=False),
    Column("valid_until", DateTime(timezone=True), nullable=False),
    Column("max_uses", Integer, nullable=False),
    Column("used_count", Integer, nullable=False, server_default="0"),
)

promo_redemptions = Table(
    "promo_redemptions",
    metadata,
    Column("code", Text, ForeignKey("promo_codes.code"), primary_key=True),
    Column("customer_id", Uuid, primary_key=True),
    Column("order_id", Uuid, nullable=False),
)

orders = Table(
    "orders",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("customer_id", Uuid, nullable=False),
    Column("email", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("subtotal_kopecks", BigInteger, nullable=False),
    Column("discount_kopecks", BigInteger, nullable=False),
    Column("delivery_fee_kopecks", BigInteger, nullable=False),
    Column("total_kopecks", BigInteger, nullable=False),
    Column("promo_code", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("cancelled_at", DateTime(timezone=True), nullable=True),
)

order_lines = Table(
    "order_lines",
    metadata,
    Column("order_id", Uuid, ForeignKey("orders.id"), primary_key=True),
    Column("line_no", Integer, primary_key=True),
    Column("sku", Text, nullable=False),
    Column("quantity", Integer, nullable=False),
    Column("unit_price_kopecks", BigInteger, nullable=False),
)


class CheckoutItem(BaseModel):
    sku: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    quantity: int = Field(ge=1, le=10)


class CheckoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: uuid.UUID
    email: Annotated[str, StringConstraints(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=254)]
    items: list[CheckoutItem] = Field(min_length=1, max_length=20)
    promo_code: str | None = None


router = APIRouter()


async def _load_order(conn: AsyncConnection, order_id: uuid.UUID) -> dict[str, Any] | None:
    order = (await conn.execute(text("SELECT * FROM orders WHERE id = :id"), {"id": order_id})).mappings().first()
    if order is None:
        return None
    lines = (
        (
            await conn.execute(
                text("SELECT * FROM order_lines WHERE order_id = :id ORDER BY line_no"),
                {"id": order_id},
            )
        )
        .mappings()
        .all()
    )
    return {
        "id": str(order["id"]),
        "customer_id": str(order["customer_id"]),
        "email": order["email"],
        "status": order["status"],
        "lines": [
            {
                "sku": line["sku"],
                "quantity": line["quantity"],
                "unit_price_kopecks": line["unit_price_kopecks"],
                "line_total_kopecks": line["unit_price_kopecks"] * line["quantity"],
            }
            for line in lines
        ],
        "subtotal_kopecks": order["subtotal_kopecks"],
        "discount_kopecks": order["discount_kopecks"],
        "delivery_fee_kopecks": order["delivery_fee_kopecks"],
        "total_kopecks": order["total_kopecks"],
        "promo_code": order["promo_code"],
        "created_at": order["created_at"].isoformat(),
        "cancelled_at": order["cancelled_at"].isoformat() if order["cancelled_at"] else None,
    }


def _promotion_from_row(row: RowMapping) -> Promotion:
    return Promotion(
        code=row["code"],
        percent=Percent(row["percent_off"]),
        min_subtotal=Money(row["min_subtotal_kopecks"]),
        max_discount=Money(row["max_discount_kopecks"]),
        valid_until=row["valid_until"],
        max_uses=row["max_uses"],
        used_count=row["used_count"],
    )


def _pricing_from_row(row: RowMapping) -> Pricing:
    return Pricing(
        subtotal=Money(kopecks=row["subtotal_kopecks"]),
        discount=Money(kopecks=row["discount_kopecks"]),
        delivery_fee=Money(kopecks=row["delivery_fee_kopecks"]),
    )


def _order_from_row(order_row: RowMapping, order_line_rows: Sequence[RowMapping]) -> Order:
    pricing = _pricing_from_row(order_row)
    lines = [
        OrderLine(
            sku=line_row["sku"],
            unit_price=Money(kopecks=line_row["unit_price_kopecks"]),
            quantity=line_row["quantity"],
        )
        for line_row in order_line_rows
    ]
    return Order(
        id=order_row["id"],
        customer_id=order_row["customer_id"],
        email=order_row["email"],
        lines=tuple(lines),
        pricing=pricing,
        promo_code=order_row["promo_code"],
        status=OrderStatus(order_row["status"]),
        created_at=order_row["created_at"],
        cancelled_at=order_row["cancelled_at"],
    )


@router.post("/v1/checkout")
async def checkout(request: Request, body: CheckoutRequest) -> JSONResponse:
    engine: AsyncEngine = request.app.state.engine
    notifier: httpx.AsyncClient = request.app.state.notifier
    now = datetime.now(UTC)

    items = merge_cart([CartItem(i.sku, i.quantity) for i in body.items])
    async with engine.begin() as conn:
        rows = (
            (
                await conn.execute(
                    text("SELECT sku, price_kopecks, stock FROM products WHERE sku = ANY(:skus)"),
                    {"skus": [item.sku for item in items]},
                )
            )
            .mappings()
            .all()
        )
        products: dict[str, Product] = {
            row["sku"]: Product(row["sku"], Money(row["price_kopecks"]), row["stock"]) for row in rows
        }

        missing = [item.sku for item in items if item.sku not in products]
        if missing:
            raise UnknownProductError(skus=missing)

        for item in items:
            products[item.sku].ensure_available(item.quantity)

        promotion = None
        promo_already_used = False
        if body.promo_code:
            code = normalize_code(body.promo_code)
            promo = (
                (await conn.execute(text("SELECT * FROM promo_codes WHERE code = :code"), {"code": code}))
                .mappings()
                .first()
            )
            if promo is None:
                raise PromoNotFoundError(code=code)

            promo_already_used = (
                await conn.execute(
                    text("SELECT 1 FROM promo_redemptions WHERE code = :code AND customer_id = :customer_id"),
                    {"code": code, "customer_id": body.customer_id},
                )
            ).first() is not None
            promotion = _promotion_from_row(promo)

        lines = [
            OrderLine(
                sku=item.sku,
                unit_price=products[item.sku].price,
                quantity=item.quantity,
            )
            for item in items
        ]
        order = Order.place(
            order_id=uuid.uuid4(),
            customer_id=body.customer_id,
            email=body.email,
            lines=lines,
            promotion=promotion,
            promo_already_used=promo_already_used,
            now=now,
        )

        for line in order.lines:
            await conn.execute(
                text("UPDATE products SET stock = :stock WHERE sku = :sku"),
                {"stock": products[line.sku].stock - line.quantity, "sku": line.sku},
            )

        await conn.execute(
            text(
                "INSERT INTO orders (id, customer_id, email, status, subtotal_kopecks, discount_kopecks, "
                "delivery_fee_kopecks, total_kopecks, promo_code, created_at) "
                "VALUES (:id, :customer_id, :email, :status, :subtotal, :discount, :delivery_fee, :total, "
                ":promo_code, :created_at)"
            ),
            {
                "id": order.id,
                "customer_id": order.customer_id,
                "email": order.email,
                "status": order.status,
                "subtotal": order.pricing.subtotal.kopecks,
                "discount": order.pricing.discount.kopecks,
                "delivery_fee": order.pricing.delivery_fee.kopecks,
                "total": order.pricing.total.kopecks,
                "promo_code": order.promo_code,
                "created_at": order.created_at,
            },
        )
        for line_no, line_item in enumerate(order.lines, start=1):
            await conn.execute(
                text(
                    "INSERT INTO order_lines (order_id, line_no, sku, quantity, unit_price_kopecks) "
                    "VALUES (:order_id, :line_no, :sku, :quantity, :price)"
                ),
                {
                    "order_id": order.id,
                    "line_no": line_no,
                    "sku": line_item.sku,
                    "quantity": line_item.quantity,
                    "price": line_item.unit_price.kopecks,
                },
            )

        if order.promo_code:
            await conn.execute(
                text("UPDATE promo_codes SET used_count = used_count + 1 WHERE code = :code"),
                {"code": order.promo_code},
            )
            await conn.execute(
                text(
                    "INSERT INTO promo_redemptions (code, customer_id, order_id) "
                    "VALUES (:code, :customer_id, :order_id)"
                ),
                {"code": order.promo_code, "customer_id": order.customer_id, "order_id": order.id},
            )

        # письмо клиенту
        response = await notifier.post(
            "/v1/notifications",
            json={
                "template": "order_created",
                "email": order.email,
                "order_id": str(order.id),
                "total_kopecks": order.pricing.total.kopecks,
            },
        )
        response.raise_for_status()

        order_data = await _load_order(conn, order.id)

    return JSONResponse(order_data, status_code=201, headers={"Location": f"/v1/orders/{order.id}"})


@router.get("/v1/orders/{order_id}")
async def get_order(request: Request, order_id: uuid.UUID) -> JSONResponse:
    engine: AsyncEngine = request.app.state.engine
    async with engine.connect() as conn:
        order = await _load_order(conn, order_id)
    if order is None:
        return problem(404, "order-not-found", "Order not found", str(order_id))
    return JSONResponse(order)


@router.post("/v1/orders/{order_id}/cancel")
async def cancel_order(request: Request, order_id: uuid.UUID) -> JSONResponse:
    engine: AsyncEngine = request.app.state.engine
    async with engine.begin() as conn:
        order_row = (
            (await conn.execute(text("SELECT * FROM orders WHERE id = :id"), {"id": order_id})).mappings().first()
        )
        if order_row is None:
            return problem(404, "order-not-found", "Order not found", str(order_id))

        order_line_rows = (
            (
                await conn.execute(
                    text("SELECT sku, quantity, unit_price_kopecks FROM order_lines WHERE order_id = :id"),
                    {"id": order_id},
                )
            )
            .mappings()
            .all()
        )
        order = _order_from_row(order_row=order_row, order_line_rows=order_line_rows)
        order.cancel(now=datetime.now(UTC))

        for line in order.lines:
            await conn.execute(
                text("UPDATE products SET stock = stock + :quantity WHERE sku = :sku"),
                {"quantity": line.quantity, "sku": line.sku},
            )

        if order.promo_code:
            await conn.execute(
                text("UPDATE promo_codes SET used_count = used_count - 1 WHERE code = :code"),
                {"code": order.promo_code},
            )
            await conn.execute(
                text("DELETE FROM promo_redemptions WHERE code = :code AND customer_id = :customer_id"),
                {"code": order.promo_code, "customer_id": order.customer_id},
            )

        await conn.execute(
            text("UPDATE orders SET status = :status, cancelled_at = :cancelled_at WHERE id = :id"),
            {"status": order.status, "cancelled_at": order.cancelled_at, "id": order_id},
        )
        result = await _load_order(conn, order_id)

    return JSONResponse(result)
