"""Фоновые задачи. Написаны, когда приложение ходило в PostgreSQL напрямую (часть 1)."""

from collections.abc import Awaitable, Callable
from datetime import date

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine


async def run_exclusive(engine: AsyncEngine, name: str, job: Callable[[], Awaitable[None]]) -> bool:
    """Выполнить `job`, если её не выполняет другой экземпляр сервиса. False — задача уже идёт."""
    async with engine.connect() as conn:
        locked = await conn.scalar(text("SELECT pg_try_advisory_lock(hashtext(:name))"), {"name": name})
        await conn.commit()  # не держим транзакцию открытой, пока идёт задача
        if not locked:
            return False
        try:
            await job()
        finally:
            await conn.execute(text("SELECT pg_advisory_unlock(hashtext(:name))"), {"name": name})
            await conn.commit()
        return True


async def revenue_report(engine: AsyncEngine, day: date) -> int:
    """Число заказов за день. Отчёт тяжёлый: ему нужно больше времени и памяти, чем запросам API."""
    async with engine.begin() as conn:
        await conn.execute(text("SET statement_timeout = '60s'"))
        await conn.execute(text("SET work_mem = '64MB'"))
        result = await conn.execute(
            text("SELECT count(*) FROM orders WHERE created_at >= :day AND created_at < CAST(:day AS date) + 1"),
            {"day": day},
        )
        return int(result.scalar_one())
