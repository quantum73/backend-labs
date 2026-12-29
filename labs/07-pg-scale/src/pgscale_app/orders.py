"""Заказы: ТВОЙ код. Сейчас он совпадает с v1.

Часть 2: операции записи возвращают позицию в WAL, по которой читатель узнаёт, догнала ли его реплика.
Часть 3: версия v2, работает с новой колонкой.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine


@dataclass(frozen=True, slots=True)
class Order:
    id: int
    customer_id: int
    status: str
    amount: int
    created_at: datetime


@dataclass(frozen=True, slots=True)
class Written:
    """Результат записи: что записано и до какой позиции WAL должна дойти реплика, чтобы это увидеть."""

    order_id: int
    lsn: str


async def create_order(engine: AsyncEngine, customer_id: int, amount: int) -> Written:
    async with engine.begin() as conn:
        result = await conn.execute(
            text("INSERT INTO orders (customer_id, amount) VALUES (:customer_id, :amount) RETURNING id"),
            {"customer_id": customer_id, "amount": amount},
        )
        order_id = int(result.scalar_one())
    return Written(order_id=order_id, lsn="0/0")  # часть 2: настоящая позиция WAL


async def change_amount(engine: AsyncEngine, order_id: int, amount: int) -> Written:
    async with engine.begin() as conn:
        await conn.execute(
            text("UPDATE orders SET amount = :amount WHERE id = :id"), {"id": order_id, "amount": amount}
        )
    return Written(order_id=order_id, lsn="0/0")  # часть 2: настоящая позиция WAL


async def get_order(conn: AsyncConnection, order_id: int) -> Order | None:
    result = await conn.execute(
        text("SELECT id, customer_id, status, amount, created_at FROM orders WHERE id = :id"), {"id": order_id}
    )
    row = result.one_or_none()
    return Order(*row) if row else None


async def customer_orders(conn: AsyncConnection, customer_id: int, *, limit: int = 20) -> list[Order]:
    result = await conn.execute(
        text("""
            SELECT id, customer_id, status, amount, created_at
            FROM orders WHERE customer_id = :customer_id
            ORDER BY created_at DESC, id DESC LIMIT :limit
        """),
        {"customer_id": customer_id, "limit": limit},
    )
    return [Order(*row) for row in result]
