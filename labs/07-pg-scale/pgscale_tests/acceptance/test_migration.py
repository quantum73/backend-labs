"""Часть 3. Миграция amount integer → amount_kopecks bigint без остановки."""

import asyncio
import os
import time
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from testcontainers.core.container import DockerContainer

from pgscale_app import db, migrate, orders, orders_v1
from pgscale_tests.conftest import engine_for, url

pytestmark = [
    pytest.mark.skipif(not os.environ.get("PGSCALE_PART3"), reason="часть 3: убери этот skipif"),
    pytest.mark.asyncio,
]

EXPAND, CONSTRAINTS, CONTRACT = sorted(db.MIGRATIONS_DIR.glob("0[123]_*.sql"))
BIG = 3_000_000_000  # 30 млн ₽ в копейках: больше integer


async def _migrate_to_constraints(admin: AsyncEngine) -> None:
    await migrate.apply_migration(admin, EXPAND)
    await migrate.backfill(admin)
    await migrate.apply_migration(admin, CONSTRAINTS)


async def _mismatched(admin: AsyncEngine) -> int:
    async with admin.connect() as conn:
        return int(
            await conn.scalar(text("SELECT count(*) FROM orders WHERE amount_kopecks IS DISTINCT FROM amount")) or 0
        )


async def _statement_files(path: Path, tmp_path: Path) -> list[Path]:
    """Файл миграции, разрезанный на команды: между любыми двумя в проде приходят запросы."""
    files = []
    for i, statement in enumerate(db.split_statements(path.read_text())):  # noqa: ASYNC240
        file = tmp_path / f"{path.stem}_{i}.sql"
        file.write_text(statement + ";\n")
        files.append(file)
    return files


async def test_v1_works_after_every_statement_of_expand(
    primary: DockerContainer, fresh_db: str, tmp_path: Path
) -> None:
    async with (
        engine_for(url(primary, "postgres", fresh_db)) as admin,
        engine_for(url(primary, "app", fresh_db)) as app,
    ):
        for file in await _statement_files(EXPAND, tmp_path):
            await migrate.apply_migration(admin, file)
            order_id = await orders_v1.create_order(app, 1, 100)
            await orders_v1.change_amount(app, order_id, 200)
        await migrate.backfill(admin)
        assert await _mismatched(admin) == 0


async def test_new_column_follows_v1_writes_after_expand(primary: DockerContainer, fresh_db: str) -> None:
    async with (
        engine_for(url(primary, "postgres", fresh_db)) as admin,
        engine_for(url(primary, "app", fresh_db)) as app,
    ):
        await migrate.apply_migration(admin, EXPAND)
        created = await orders_v1.create_order(app, 1, 100)
        await orders_v1.change_amount(app, 1, 777)
        async with admin.connect() as conn:
            rows = await conn.execute(
                text("SELECT amount_kopecks FROM orders WHERE id IN (1, :id) ORDER BY id"), {"id": created}
            )
            assert list(rows.scalars()) == [777, 100]


async def test_v1_and_v2_see_each_others_writes(primary: DockerContainer, fresh_db: str) -> None:
    async with (
        engine_for(url(primary, "postgres", fresh_db)) as admin,
        engine_for(url(primary, "app", fresh_db)) as app,
    ):
        await _migrate_to_constraints(admin)
        old = await orders_v1.create_order(app, 1, 100)
        new = (await orders.create_order(app, 1, 200)).order_id
        await orders.change_amount(app, old, 101)
        await orders_v1.change_amount(app, new, 201)
        async with app.connect() as conn:
            for module in (orders_v1, orders):
                seen = {o.id: o.amount for o in await module.customer_orders(conn, 1, limit=2)}
                assert seen == {old: 101, new: 201}
        assert await _mismatched(admin) == 0


async def test_v2_works_after_every_statement_of_contract(
    primary: DockerContainer, fresh_db: str, tmp_path: Path
) -> None:
    async with (
        engine_for(url(primary, "postgres", fresh_db)) as admin,
        engine_for(url(primary, "app", fresh_db)) as app,
    ):
        await _migrate_to_constraints(admin)
        for file in await _statement_files(CONTRACT, tmp_path):
            await migrate.apply_migration(admin, file)
            written = await orders.create_order(app, 1, 100)
            await orders.change_amount(app, written.order_id, 200)
        written = await orders.create_order(app, 1, BIG)
        async with app.connect() as conn:
            order = await orders.get_order(conn, written.order_id)
        assert order is not None
        assert order.amount == BIG
        async with admin.connect() as conn:
            columns = await conn.execute(
                text("SELECT attname, attnotnull FROM pg_attribute WHERE attrelid = 'orders'::regclass AND attnum > 0")
            )
            not_null = {column.attname: column.attnotnull for column in columns}
        assert "amount" not in not_null
        assert not_null["amount_kopecks"], "новая колонка должна быть NOT NULL"


async def test_new_amount_must_be_positive(primary: DockerContainer, fresh_db: str) -> None:
    async with (
        engine_for(url(primary, "postgres", fresh_db)) as admin,
        engine_for(url(primary, "app", fresh_db)) as app,
    ):
        await _migrate_to_constraints(admin)
        await migrate.apply_migration(admin, CONTRACT)
        with pytest.raises(Exception, match="check constraint"):
            await orders.create_order(app, 1, 0)


async def test_migration_can_be_applied_twice(primary: DockerContainer, fresh_db: str) -> None:
    """Шаг упал посередине — его запускают ещё раз."""
    async with engine_for(url(primary, "postgres", fresh_db)) as admin:
        for _ in range(2):
            await migrate.apply_migration(admin, EXPAND)
        await migrate.backfill(admin)
        for path in (CONSTRAINTS, CONSTRAINTS, CONTRACT, CONTRACT):
            await migrate.apply_migration(admin, path)


async def test_migration_does_not_block_the_queue(primary: DockerContainer, fresh_db: str) -> None:
    """Открытая транзакция держит таблицу 3 секунды. Миграция ждёт её, а запросы API — нет."""
    async with (
        engine_for(url(primary, "postgres", fresh_db)) as admin,
        engine_for(url(primary, "app", fresh_db)) as app,
    ):
        async with app.connect() as conn:  # прогреть соединение
            await orders_v1.get_order(conn, 1)

        async def report() -> None:
            async with admin.begin() as conn:
                await conn.execute(text("SELECT count(*) FROM orders"))
                await asyncio.sleep(3)

        reporting = asyncio.create_task(report())
        await asyncio.sleep(0.3)
        migration = asyncio.create_task(migrate.apply_migration(admin, EXPAND))
        worst = 0.0
        while not reporting.done():
            started = time.perf_counter()
            async with app.connect() as conn:
                await orders_v1.get_order(conn, 1)
            worst = max(worst, time.perf_counter() - started)
            await asyncio.sleep(0.01)
        await reporting
        await asyncio.wait_for(migration, timeout=30)
        assert worst < 1.5, f"запрос API ждал {worst:.1f} s в очереди за миграцией"


async def test_backfill_uses_small_transactions_and_is_idempotent(primary: DockerContainer, fresh_db: str) -> None:
    async with engine_for(url(primary, "postgres", fresh_db)) as admin:
        await migrate.apply_migration(admin, EXPAND)
        assert await migrate.backfill(admin, batch_size=500) == 5000
        async with admin.connect() as conn:
            biggest = await conn.scalar(
                text("SELECT max(n) FROM (SELECT count(*) AS n FROM orders GROUP BY xmin::text) AS t")
            )
        assert biggest <= 500
        assert await _mismatched(admin) == 0
        assert await migrate.backfill(admin, batch_size=500) == 0


async def test_backfill_pauses_while_replica_lags(
    primary: DockerContainer, replica_admin: AsyncEngine, fresh_db: str
) -> None:
    async with engine_for(url(primary, "postgres", fresh_db)) as admin:
        await migrate.apply_migration(admin, EXPAND)
        async with replica_admin.begin() as conn:
            await conn.execute(text("SELECT pg_wal_replay_pause()"))
        backfill = asyncio.create_task(migrate.backfill(admin, batch_size=100, max_lag_bytes=64 * 1024))
        await asyncio.sleep(2)
        assert not backfill.done(), "реплика отстала больше порога, но backfill не остановился"
        async with admin.connect() as conn:
            assert await conn.scalar(text("SELECT count(*) FROM orders WHERE amount_kopecks IS NULL")) > 0
        async with replica_admin.begin() as conn:
            await conn.execute(text("SELECT pg_wal_replay_resume()"))
        assert await asyncio.wait_for(backfill, timeout=30) == 5000
