import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from loyalty_app.db import accounts


@asynccontextmanager
async def rolled_back(engine: AsyncEngine) -> AsyncIterator[AsyncConnection]:
    """Изоляция откатом: всё, что тест записал через соединение, исчезает после выхода из блока."""
    async with engine.connect() as connection:
        transaction = await connection.begin()
        try:
            yield connection
        finally:
            await transaction.rollback()


async def visible_to_other_connection(engine: AsyncEngine, customer_id: uuid.UUID) -> bool:
    async with engine.connect() as other:
        count = await other.scalar(
            select(func.count()).select_from(accounts).where(accounts.c.customer_id == customer_id)
        )
    return count == 1
