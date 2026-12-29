"""Часть 2. Чтение с реплики без потери собственных записей."""

import asyncio
import os
import time
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from testcontainers.core.container import DockerContainer

from pgscale_app import db, orders
from pgscale_app.routing import ReadRouter
from pgscale_tests.conftest import url

pytestmark = [
    pytest.mark.skipif(not os.environ.get("PGSCALE_PART2"), reason="часть 2: убери этот skipif"),
    pytest.mark.asyncio,
]


@pytest_asyncio.fixture
async def primary_app(primary: DockerContainer) -> AsyncIterator[AsyncEngine]:
    engine = db.make_engine(url(primary, "app"))
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def replica_app(replica: DockerContainer) -> AsyncIterator[AsyncEngine]:
    engine = db.make_engine(url(replica, "app"))
    yield engine
    await engine.dispose()


async def on_replica(conn: AsyncConnection) -> bool:
    return bool(await conn.scalar(text("SELECT pg_is_in_recovery()")))


async def pause_replay(replica_admin: AsyncEngine) -> None:
    async with replica_admin.begin() as conn:
        await conn.execute(text("SELECT pg_wal_replay_pause()"))
        while await conn.scalar(text("SELECT pg_get_wal_replay_pause_state()")) != "paused":  # noqa: ASYNC110
            await asyncio.sleep(0.01)


async def test_lsn_covers_the_commit_record(admin: AsyncEngine, primary_app: AsyncEngine) -> None:
    """Реплика показывает строку только после записи COMMIT, поэтому LSN вставки недостаточно."""
    async with admin.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_walinspect"))
        start = await conn.scalar(text("SELECT pg_current_wal_lsn()::text"))
    written = await orders.create_order(primary_app, 1, 100)
    changed = await orders.change_amount(primary_app, written.order_id, 200)
    async with admin.connect() as conn:
        commits = await conn.execute(
            text("""
                SELECT end_lsn::text, end_lsn <= CAST(CAST(:first AS text) AS pg_lsn),
                       end_lsn <= CAST(CAST(:second AS text) AS pg_lsn)
                FROM pg_get_wal_records_info(CAST(CAST(:start AS text) AS pg_lsn), pg_current_wal_lsn())
                WHERE resource_manager = 'Transaction' AND record_type = 'COMMIT' ORDER BY start_lsn
            """),
            {"start": start, "first": written.lsn, "second": changed.lsn},
        )
        first, second = [row for row in commits if row][:2]
    assert first[1], f"create_order вернул {written.lsn}, COMMIT заканчивается на {first[0]}"
    assert second[2], f"change_amount вернул {changed.lsn}, COMMIT заканчивается на {second[0]}"


async def test_fresh_replica_serves_reads(
    primary_app: AsyncEngine, replica_app: AsyncEngine, replica_admin: AsyncEngine
) -> None:
    router = ReadRouter(primary_app, replica_app, max_wait=2)
    written = await orders.create_order(primary_app, 1, 100)
    for min_lsn in (None, written.lsn):
        async with router.read(min_lsn) as conn:
            assert await on_replica(conn)
    async with router.read(written.lsn) as conn:
        assert await orders.get_order(conn, written.order_id) is not None


async def test_own_write_is_visible_when_replica_lags(
    primary_app: AsyncEngine, replica_app: AsyncEngine, replica_admin: AsyncEngine
) -> None:
    router = ReadRouter(primary_app, replica_app, max_wait=0.2)
    await pause_replay(replica_admin)
    written = await orders.create_order(primary_app, 1, 100)
    async with router.read(written.lsn) as conn:
        assert await orders.get_order(conn, written.order_id) is not None
        assert not await on_replica(conn)
    async with router.read() as conn:  # свежесть не важна — остаёмся на реплике
        assert await on_replica(conn)


async def test_waits_for_replica_that_catches_up(
    primary_app: AsyncEngine, replica_app: AsyncEngine, replica_admin: AsyncEngine
) -> None:
    router = ReadRouter(primary_app, replica_app, max_wait=5)
    await pause_replay(replica_admin)
    written = await orders.create_order(primary_app, 1, 100)

    async def resume_later() -> None:
        await asyncio.sleep(0.3)
        async with replica_admin.begin() as conn:
            await conn.execute(text("SELECT pg_wal_replay_resume()"))

    resume = asyncio.create_task(resume_later())
    async with router.read(written.lsn) as conn:
        assert await on_replica(conn)
        assert await orders.get_order(conn, written.order_id) is not None
    await resume


async def test_unreachable_replica_falls_back_to_primary(primary_app: AsyncEngine, unused_tcp_port: int) -> None:
    replica = db.make_engine(f"postgresql+asyncpg://app:app@127.0.0.1:{unused_tcp_port}/shop")
    router = ReadRouter(primary_app, replica, max_wait=0.2)
    async with router.read("0/0") as conn:
        assert not await on_replica(conn)
    await replica.dispose()


async def test_hanging_replica_does_not_slow_down_reads(primary_app: AsyncEngine) -> None:
    """Реплика принимает соединение и молчит: так выглядит зависший узел или обрыв сети."""
    opened: list[asyncio.StreamWriter] = []
    server = await asyncio.start_server(lambda _, writer: opened.append(writer), "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    replica = db.make_engine(f"postgresql+asyncpg://app:app@127.0.0.1:{port}/shop")
    router = ReadRouter(primary_app, replica, max_wait=0.2)
    try:
        started = time.perf_counter()
        for _ in range(5):
            async with router.read("0/0") as conn:
                assert not await on_replica(conn)
        assert time.perf_counter() - started < 1.5  # 5 чтений: не каждое платит за таймаут
    finally:
        for writer in opened:
            writer.close()
        server.close()
        await asyncio.sleep(0)
        await replica.dispose()


async def test_error_of_the_caller_is_not_swallowed(
    primary_app: AsyncEngine, replica_app: AsyncEngine, replica_admin: AsyncEngine
) -> None:
    router = ReadRouter(primary_app, replica_app, max_wait=2)
    with pytest.raises(OSError, match="ошибка вызывающего кода"):
        async with router.read():
            raise OSError("ошибка вызывающего кода")
