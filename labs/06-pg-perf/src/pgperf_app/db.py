"""Схема, генератор данных и применение SQL-файлов."""

import re
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

SQL_DIR = Path(__file__).resolve().parents[2] / "sql"


def split_statements(script: str) -> list[str]:
    """Команды файла по одной: `;` в конце строки завершает команду, строки `--` — комментарии."""
    lines = [line for line in script.splitlines() if not line.lstrip().startswith("--")]
    parts = re.split(r";[ \t]*$", "\n".join(lines), flags=re.MULTILINE)
    return [part.strip() for part in parts if part.strip()]


async def run_script(conn: AsyncConnection, script: str) -> None:
    """Скрипт целиком одним запросом (simple query protocol): так выполняются функции с `$$ … ; … $$`."""
    raw = await conn.get_raw_connection()
    await raw.driver_connection.execute(script)  # type: ignore[union-attr]


async def run_statements(engine: AsyncEngine, script: str) -> None:
    """Команды по одной в autocommit: CREATE INDEX CONCURRENTLY и VACUUM нельзя выполнять в транзакции."""
    async with engine.connect() as conn:
        autocommit = await conn.execution_options(isolation_level="AUTOCOMMIT")
        for statement in split_statements(script):
            await autocommit.exec_driver_sql(statement)


async def create_schema(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
        await run_script(conn, (SQL_DIR / "schema.sql").read_text())


async def seed(engine: AsyncEngine, *, sellers: int, customers: int, orders: int, days: int = 1065) -> None:
    """Сгенерировать данные, затем добавить внешние ключи и «старые» индексы orders (after_load.sql)."""
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT seed(:sellers, :customers, :orders, p_days => :days)"),
            {"sellers": sellers, "customers": customers, "orders": orders, "days": days},
        )
        await run_script(conn, (SQL_DIR / "after_load.sql").read_text())


async def apply_indexes(engine: AsyncEngine) -> None:
    await run_statements(engine, (SQL_DIR / "indexes.sql").read_text())


async def vacuum_analyze(engine: AsyncEngine) -> None:
    await run_statements(engine, "VACUUM (ANALYZE);")
