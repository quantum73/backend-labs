"""Заказы, версия 1: код, который сейчас в проде. НЕ меняем.

В части 3 экземпляры v1 работают одновременно с твоей v2 (orders.py): так выглядит rolling update.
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


async def create_order(engine: AsyncEngine, customer_id: int, amount: int) -> int:
    async with engine.begin() as conn:
        result = await conn.execute(
            text("INSERT INTO orders (customer_id, amount) VALUES (:customer_id, :amount) RETURNING id"),
            {"customer_id": customer_id, "amount": amount},
        )
        return int(result.scalar_one())


async def change_amount(engine: AsyncEngine, order_id: int, amount: int) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text("UPDATE orders SET amount = :amount WHERE id = :id"), {"id": order_id, "amount": amount}
        )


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
