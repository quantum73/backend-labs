"""Часть 1. Приложение за PgBouncer в режиме transaction pooling."""

import asyncio
import os
from datetime import date

import asyncpg
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from pgscale_app import db, jobs, orders

pytestmark = [
    pytest.mark.skipif(not os.environ.get("PGSCALE_PART1"), reason="часть 1: убери этот skipif"),
    pytest.mark.asyncio,
]

SERVER_LIMIT = 25  # столько соединений к PostgreSQL хватает 200 клиентам


async def test_many_clients_share_few_server_connections(pooler_url: str, admin: AsyncEngine) -> None:
    dsn = pooler_url.replace("+asyncpg", "")
    clients = await asyncio.gather(*(asyncpg.connect(dsn, timeout=10) for _ in range(200)))
    try:
        for _ in range(3):
            answers = await asyncio.gather(*(c.fetchval("SELECT 1", timeout=10) for c in clients))
            assert answers == [1] * 200
        async with admin.connect() as conn:
            servers = await conn.scalar(text("SELECT count(*) FROM pg_stat_activity WHERE usename = 'app'"))
    finally:
        await asyncio.gather(*(c.close(timeout=5) for c in clients))
    assert servers <= SERVER_LIMIT


async def test_engine_works_under_concurrency(pooler_url: str) -> None:
    """Prepared statements: один клиент попадает на разные серверные соединения."""
    engine = db.make_engine(pooler_url, pool_size=40)

    async def client(i: int) -> None:
        for _ in range(10):
            written = await orders.create_order(engine, 1 + i, 100 + i)
            async with engine.connect() as conn:
                order = await orders.get_order(conn, written.order_id)
            assert order is not None
            assert order.amount == 100 + i

    try:
        await asyncio.gather(*(client(i) for i in range(40)))
    finally:
        await engine.dispose()


async def _settings_of_all_servers(engine: AsyncEngine, n: int = 15) -> set[tuple[str, str]]:
    """Настройки, которые видят `n` одновременных транзакций, то есть `n` разных серверных соединений."""

    async def one() -> tuple[str, str]:
        async with engine.begin() as conn:
            row = await conn.execute(
                text("SELECT current_setting('statement_timeout'), current_setting('work_mem') FROM pg_sleep(0.2)")
            )
            timeout, work_mem = row.one()
            return timeout, work_mem

    return set(await asyncio.gather(*(one() for _ in range(n))))


async def test_every_query_is_limited_to_5_seconds(pooler_url: str) -> None:
    engine = db.make_engine(pooler_url, pool_size=15)
    try:
        assert {timeout for timeout, _ in await _settings_of_all_servers(engine)} == {"5s"}
    finally:
        await engine.dispose()


async def test_report_settings_do_not_leak_to_other_clients(pooler_url: str) -> None:
    reports, api = db.make_engine(pooler_url, pool_size=1), db.make_engine(pooler_url, pool_size=15)
    try:
        before = await _settings_of_all_servers(api)
        await jobs.revenue_report(reports, date(2026, 12, 1))
        assert await _settings_of_all_servers(api) == before
    finally:
        await reports.dispose()
        await api.dispose()


async def test_exclusive_job_can_run_again_when_connections_are_busy(pooler_url: str) -> None:
    """Пока задача идёт, другие клиенты занимают серверные соединения — и блокировка всё равно освобождается."""
    engine, others = db.make_engine(pooler_url, pool_size=5), db.make_engine(pooler_url, pool_size=5)
    busy: list[asyncio.Task[None]] = []

    async def hold_connection() -> None:
        async with others.begin() as conn:
            await conn.execute(text("SELECT pg_sleep(0.5)"))

    async def job() -> None:
        busy.extend(asyncio.create_task(hold_connection()) for _ in range(3))
        await asyncio.sleep(0.2)

    async def quick() -> None:
        return None

    try:
        assert await jobs.run_exclusive(engine, "nightly", job)
        await asyncio.gather(*busy)
        assert [await jobs.run_exclusive(others, "nightly", quick) for _ in range(5)] == [True] * 5
    finally:
        await engine.dispose()
        await others.dispose()


async def test_exclusive_job_does_not_run_twice_at_once(pooler_url: str) -> None:
    engine = db.make_engine(pooler_url, pool_size=10)
    running = overlaps = 0

    async def job() -> None:
        nonlocal running, overlaps
        running += 1
        overlaps += running > 1
        await asyncio.sleep(0.3)
        running -= 1

    try:
        results = await asyncio.gather(*(jobs.run_exclusive(engine, "report", job) for _ in range(8)))
    finally:
        await engine.dispose()
    assert overlaps == 0
    assert results.count(True) == 1


async def test_exclusive_job_releases_lock_after_failure(pooler_url: str) -> None:
    engine = db.make_engine(pooler_url, pool_size=2)

    async def broken() -> None:
        raise RuntimeError("задача упала")

    async def fine() -> None:
        return None

    try:
        with pytest.raises(RuntimeError, match="задача упала"):
            await jobs.run_exclusive(engine, "fragile", broken)
        assert await jobs.run_exclusive(engine, "fragile", fine)
    finally:
        await engine.dispose()
