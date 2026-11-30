from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import RowMapping, delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from checkout_app.adapters.sql.tables import order_lines, orders, products, promo_codes, promo_redemptions
from checkout_app.application.ports import ConcurrencyConflictError, StoredDataError
from checkout_app.domain.catalog import Product
from checkout_app.domain.errors import InsufficientStockError, PromoExhaustedError
from checkout_app.domain.money import Money, Percent
from checkout_app.domain.order import CartItem, Order, OrderLine, OrderStatus
from checkout_app.domain.pricing import Pricing
from checkout_app.domain.promotion import Promotion


def _checked[T](row: RowMapping, *, table: str, key: str, field: str, build: Callable[[int], T]) -> T:
    # В БД нет CHECK, поэтому значение, которое не принимает value object - битые данные.
    # Кидаем не ValueError из домена, а понятную ошибку на границе.
    value = row[field]
    try:
        return build(value)
    except ValueError as exc:
        raise StoredDataError(table=table, key=row[key], field=field, value=value) from exc


def promotion_from_row(row: RowMapping) -> Promotion:
    def money(field: str) -> Money:
        return _checked(row, table="promo_codes", key="code", field=field, build=Money)

    return Promotion(
        code=row["code"],
        percent=_checked(row, table="promo_codes", key="code", field="percent_off", build=Percent),
        min_subtotal=money("min_subtotal_kopecks"),
        max_discount=money("max_discount_kopecks"),
        valid_until=row["valid_until"],
        max_uses=row["max_uses"],
        used_count=row["used_count"],
    )


def product_from_row(row: RowMapping) -> Product:
    price = _checked(row, table="products", key="sku", field="price_kopecks", build=Money)
    return Product(row["sku"], price, row["stock"])


def pricing_from_row(row: RowMapping) -> Pricing:
    def money(field: str) -> Money:
        return _checked(row, table="orders", key="id", field=field, build=Money)

    return Pricing(
        subtotal=money("subtotal_kopecks"),
        discount=money("discount_kopecks"),
        delivery_fee=money("delivery_fee_kopecks"),
    )


def order_from_row(order_row: RowMapping, order_line_rows: Sequence[RowMapping]) -> Order:
    lines = [
        OrderLine(
            sku=line_row["sku"],
            unit_price=_checked(line_row, table="order_lines", key="order_id", field="unit_price_kopecks", build=Money),
            quantity=line_row["quantity"],
        )
        for line_row in order_line_rows
    ]
    return Order(
        id=order_row["id"],
        customer_id=order_row["customer_id"],
        email=order_row["email"],
        lines=tuple(lines),
        pricing=pricing_from_row(order_row),
        promo_code=order_row["promo_code"],
        status=OrderStatus(order_row["status"]),
        created_at=order_row["created_at"],
        cancelled_at=order_row["cancelled_at"],
        version=order_row["version"],
    )


@dataclass
class SqlProductRepository:
    conn: AsyncConnection

    async def get_many(self, skus: Collection[str]) -> dict[str, Product]:
        stmt = select(products.c.sku, products.c.price_kopecks, products.c.stock).where(products.c.sku.in_(skus))
        rows = (await self.conn.execute(stmt)).mappings().all()
        return {row["sku"]: product_from_row(row) for row in rows}

    async def reserve(self, items: Sequence[CartItem]) -> None:
        async with self.conn.begin_nested():
            for item in sorted(items, key=lambda i: i.sku):
                stmt = (
                    update(products)
                    .where(products.c.sku == item.sku, products.c.stock >= item.quantity)
                    .values(stock=products.c.stock - item.quantity)
                )
                result = await self.conn.execute(stmt)
                if result.rowcount != 1:
                    available = await self.conn.scalar(select(products.c.stock).where(products.c.sku == item.sku))
                    raise InsufficientStockError(sku=item.sku, requested=item.quantity, available=available or 0)

    async def release(self, items: Sequence[CartItem]) -> None:
        for item in sorted(items, key=lambda i: i.sku):
            stmt = update(products).where(products.c.sku == item.sku).values(stock=products.c.stock + item.quantity)
            await self.conn.execute(stmt)


@dataclass
class SqlPromotionRepository:
    conn: AsyncConnection

    async def get(self, code: str) -> Promotion | None:
        row = (await self.conn.execute(select(promo_codes).where(promo_codes.c.code == code))).mappings().first()
        return promotion_from_row(row) if row is not None else None

    async def is_redeemed_by(self, code: str, customer_id: UUID) -> bool:
        stmt = (
            select(1)
            .select_from(promo_redemptions)
            .where(
                promo_redemptions.c.code == code,
                promo_redemptions.c.customer_id == customer_id,
            )
        )
        return (await self.conn.execute(stmt)).first() is not None

    async def redeem(self, code: str, customer_id: UUID, order_id: UUID) -> None:
        stmt_update = (
            update(promo_codes)
            .where(
                promo_codes.c.code == code,
                promo_codes.c.used_count < promo_codes.c.max_uses,
            )
            .values(used_count=promo_codes.c.used_count + 1)
        )
        if (await self.conn.execute(stmt_update)).rowcount != 1:
            raise PromoExhaustedError(code=code)

        stmt_insert = insert(promo_redemptions).values(code=code, customer_id=customer_id, order_id=order_id)
        await self.conn.execute(stmt_insert)

    async def release(self, code: str, customer_id: UUID) -> None:
        stmt_update = (
            update(promo_codes).where(promo_codes.c.code == code).values(used_count=promo_codes.c.used_count - 1)
        )
        await self.conn.execute(stmt_update)

        stmt_delete = delete(promo_redemptions).where(
            promo_redemptions.c.code == code,
            promo_redemptions.c.customer_id == customer_id,
        )
        await self.conn.execute(stmt_delete)


@dataclass
class SqlOrderRepository:
    conn: AsyncConnection

    async def add(self, order: Order) -> None:
        stmt = insert(orders).values(
            id=order.id,
            customer_id=order.customer_id,
            email=order.email,
            status=order.status,
            subtotal_kopecks=order.pricing.subtotal.kopecks,
            discount_kopecks=order.pricing.discount.kopecks,
            delivery_fee_kopecks=order.pricing.delivery_fee.kopecks,
            total_kopecks=order.pricing.total.kopecks,
            promo_code=order.promo_code,
            created_at=order.created_at,
            version=order.version,
        )
        await self.conn.execute(stmt)

        rows = [
            {
                "order_id": order.id,
                "line_no": line_no,
                "sku": line_item.sku,
                "quantity": line_item.quantity,
                "unit_price_kopecks": line_item.unit_price.kopecks,
            }
            for line_no, line_item in enumerate(order.lines, start=1)
        ]
        await self.conn.execute(insert(order_lines), rows)

    async def get(self, order_id: UUID) -> Order | None:
        order_row = (await self.conn.execute(select(orders).where(orders.c.id == order_id))).mappings().first()
        if order_row is None:
            return None

        stmt_lines = select(order_lines).where(order_lines.c.order_id == order_id).order_by(order_lines.c.line_no)
        line_rows = (await self.conn.execute(stmt_lines)).mappings().all()
        return order_from_row(order_row, line_rows)

    async def save(self, order: Order) -> None:
        stmt = (
            update(orders)
            .where(orders.c.id == order.id, orders.c.version == order.version)
            .values(status=order.status, cancelled_at=order.cancelled_at, version=order.version + 1)
        )
        if (await self.conn.execute(stmt)).rowcount != 1:
            raise ConcurrencyConflictError(order_id=order.id)
