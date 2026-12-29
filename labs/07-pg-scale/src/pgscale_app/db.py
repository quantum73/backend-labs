"""Движок приложения, схема и применение SQL-файлов."""

import re
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

LAB_DIR = Path(__file__).resolve().parents[2]
SQL_DIR = LAB_DIR / "sql"
MIGRATIONS_DIR = LAB_DIR / "migrations"


def make_engine(url: str, *, pool_size: int = 10) -> AsyncEngine:
    """Движок приложения. Каждый запрос приложения ограничен 5 секундами.

    Часть 1: через PgBouncer этот движок не подключается. Разберись почему и почини.
    """
    return create_async_engine(
        url,
        pool_size=pool_size,
        max_overflow=0,
        connect_args={"server_settings": {"application_name": "shop-api", "statement_timeout": "5000"}},
    )


def split_statements(script: str) -> list[str]:
    """Команды файла по одной. `;` внутри `$$ … $$` (тела функций и DO) команду не завершает."""
    code = "\n".join(line for line in script.splitlines() if not line.lstrip().startswith("--"))
    statements, current = [], ""
    for i, chunk in enumerate(code.split("$$")):
        if i % 2:  # внутри $$ … $$
            current += f"$${chunk}$$"
            continue
        head, *rest = re.split(r";[ \t]*$", chunk, flags=re.MULTILINE)
        current += head
        for part in rest:
            statements.append(current)
            current = part
    statements.append(current)
    return [s.strip() for s in statements if s.strip()]


async def run_script(conn: AsyncConnection, script: str) -> None:
    """Скрипт целиком одним запросом (simple query protocol). Все команды — в одной транзакции."""
    raw = await conn.get_raw_connection()
    await raw.driver_connection.execute(script)  # type: ignore[union-attr]


async def create_schema(admin: AsyncEngine) -> None:
    async with admin.begin() as conn:
        await conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
        await conn.execute(text("GRANT USAGE ON SCHEMA public TO app"))
        await run_script(conn, (SQL_DIR / "schema.sql").read_text())


async def seed(admin: AsyncEngine, *, customers: int, orders: int) -> None:
    async with admin.begin() as conn:
        await conn.execute(text("SELECT seed(:customers, :orders)"), {"customers": customers, "orders": orders})
    async with admin.connect() as conn:
        autocommit = await conn.execution_options(isolation_level="AUTOCOMMIT")
        await autocommit.execute(text("VACUUM (ANALYZE) orders"))


async def apply_roles(admin: AsyncEngine) -> None:
    statements = split_statements((SQL_DIR / "roles.sql").read_text())
    async with admin.begin() as conn:
        for statement in statements:
            await conn.exec_driver_sql(statement)
