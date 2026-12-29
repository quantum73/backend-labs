"""Инструменты замеров: наплыв соединений, нагрузка во время миграции, устаревшие чтения, учения по failover.

Готовый код, менять не нужно. Запуск — через `uv run pgscale --help`.
"""

import asyncio
import random
import sys
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

import asyncpg  # type: ignore[import-untyped]
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from pgscale_app import orders, orders_v1
from pgscale_app.routing import ReadRouter

CUSTOMERS = 1000  # покупатели, с которыми работает нагрузка
CLIENT_TIMEOUT_S = 10.0


def echo(line: str) -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def percentile(values: list[float], q: float) -> float:
    return sorted(values)[min(len(values) - 1, int(len(values) * q))] if values else 0.0


def describe_error(e: BaseException) -> str:
    original = e.orig.__cause__ if isinstance(e, DBAPIError) and e.orig is not None else e
    lines = str(original).splitlines()
    return f"{type(original).__name__}: {lines[0][:90] if lines else ''}"


# --- Часть 1: наплыв клиентов ---------------------------------------------------------------------------------------


@dataclass(slots=True)
class StormResult:
    clients: int
    connected: int = 0
    transactions: int = 0
    elapsed_s: float = 0.0
    latencies_ms: list[float] = field(default_factory=list)
    errors: Counter[str] = field(default_factory=Counter)


async def storm(dsn: str, *, clients: int, seconds: float, think_ms: float) -> StormResult:
    """`clients` соединений, как у множества подов. Каждый клиент: короткая транзакция, пауза `think_ms`, снова."""
    result = StormResult(clients=clients)
    ready = asyncio.Barrier(clients + 1)

    async def client(seed: int) -> None:
        rng = random.Random(seed)  # noqa: S311 — параметры нагрузки, не криптография
        conn: asyncpg.Connection | None = None
        try:
            conn = await asyncpg.connect(dsn, timeout=CLIENT_TIMEOUT_S)
            result.connected += 1
        except (OSError, TimeoutError, asyncpg.PostgresError) as e:
            result.errors[describe_error(e)] += 1
        await ready.wait()
        if conn is None:
            return
        deadline = time.perf_counter() + seconds
        try:
            while time.perf_counter() < deadline:
                started = time.perf_counter()
                await conn.fetch(
                    "SELECT id, status FROM orders WHERE customer_id = $1 ORDER BY created_at DESC, id DESC LIMIT 20",
                    rng.randint(1, CUSTOMERS),
                    timeout=CLIENT_TIMEOUT_S,
                )
                result.latencies_ms.append((time.perf_counter() - started) * 1000)
                result.transactions += 1
                await asyncio.sleep(think_ms / 1000 * rng.uniform(0.5, 1.5))
        except (OSError, TimeoutError, asyncpg.PostgresError, asyncpg.InterfaceError) as e:
            result.errors[describe_error(e)] += 1
        finally:
            conn.terminate()

    async with asyncio.TaskGroup() as tg:
        for i in range(clients):
            tg.create_task(client(i))
        await ready.wait()
        started = time.perf_counter()
    result.elapsed_s = time.perf_counter() - started
    return result


# --- Часть 2: устаревшие чтения -------------------------------------------------------------------------------------


@dataclass(slots=True)
class StaleResult:
    reads: int = 0
    stale: int = 0
    from_replica: int = 0
    latencies_ms: list[float] = field(default_factory=list)


async def stale_reads(primary: AsyncEngine, router: ReadRouter, *, seconds: float, writers: int = 4) -> StaleResult:
    """Клиент создаёт заказ и сразу открывает его через ReadRouter. Не нашёл — чтение устаревшее."""
    result = StaleResult()
    deadline = time.perf_counter() + seconds

    async def client(seed: int) -> None:
        rng = random.Random(seed)  # noqa: S311
        while time.perf_counter() < deadline:
            written = await orders.create_order(primary, rng.randint(1, CUSTOMERS), rng.randint(1, 10**6))
            started = time.perf_counter()
            async with router.read(written.lsn) as conn:
                found = await orders.get_order(conn, written.order_id)
                on_replica = bool(await conn.scalar(text("SELECT pg_is_in_recovery()")))
            result.latencies_ms.append((time.perf_counter() - started) * 1000)
            result.reads += 1
            result.stale += found is None
            result.from_replica += on_replica

    async with asyncio.TaskGroup() as tg:
        for i in range(writers):
            tg.create_task(client(i))
    return result


# --- Часть 3: нагрузка во время миграции ----------------------------------------------------------------------------


@dataclass(slots=True)
class LoadResult:
    operations: int = 0
    latencies_ms: list[float] = field(default_factory=list)
    errors: Counter[str] = field(default_factory=Counter)


class _Load:
    def __init__(self, engine: AsyncEngine, version: str) -> None:
        self.result = LoadResult()
        self._engine = engine
        self._version = version
        self._window: list[float] = []
        self._errors: Counter[str] = Counter()

    async def _operation(self, rng: random.Random, *, v2: bool) -> None:
        customer, amount = rng.randint(1, CUSTOMERS), rng.randint(1, 10**6)
        kind = rng.choices(["read", "create", "change"], weights=[6, 2, 2])[0]
        if kind == "read":
            async with self._engine.connect() as conn:
                await (orders if v2 else orders_v1).customer_orders(conn, customer)
            return
        if v2:
            order_id = (await orders.create_order(self._engine, customer, amount)).order_id
        else:
            order_id = await orders_v1.create_order(self._engine, customer, amount)
        if kind == "change":
            await (orders if v2 else orders_v1).change_amount(self._engine, order_id, amount + 1)
            # При mixed результат читает другая версия: сумма обязана совпасть.
            reader_v2 = not v2 if self._version == "mixed" else v2
            async with self._engine.connect() as conn:
                seen = await (orders if reader_v2 else orders_v1).get_order(conn, order_id)
            if seen is None or seen.amount != amount + 1:
                self._errors["НЕСОГЛАСОВАННЫЕ ДАННЫЕ: прочитана не та сумма, что записана"] += 1

    async def worker(self, i: int, deadline: float) -> None:
        rng = random.Random(i)  # noqa: S311
        v2 = self._version == "v2" or (self._version == "mixed" and i % 2 == 1)
        while time.perf_counter() < deadline:
            started = time.perf_counter()
            try:
                await self._operation(rng, v2=v2)
            except Exception as e:  # любая ошибка клиента — результат замера, а не повод остановить нагрузку
                self._errors[describe_error(e)] += 1
                await asyncio.sleep(0.05)
            else:
                self._window.append((time.perf_counter() - started) * 1000)
            await asyncio.sleep(0.005)

    def flush(self, second: int, *, stopped: bool) -> None:
        window, errors = self._window, self._errors
        if not window and not errors and stopped:
            return
        shown = "; ".join(f"{n}x {e}" for e, n in errors.most_common(2))
        worst = f"max {max(window):7.1f} ms" if window else "НИ ОДНОЙ ОПЕРАЦИИ"
        echo(f"{second:4d} s  ops {len(window):5d}  p99 {percentile(window, 0.99):7.1f} ms  {worst}  {shown}")
        self.result.operations += len(window)
        self.result.latencies_ms += window
        self.result.errors += errors
        window.clear()
        errors.clear()


async def load(engine: AsyncEngine, *, seconds: float, version: str, workers: int = 10) -> LoadResult:
    """Постоянная нагрузка: чтение, создание, изменение суммы. Раз в секунду — строка с худшей задержкой и ошибками.

    version: v1 — старый код, v2 — orders.py, mixed — половина воркеров на каждой версии (rolling update).
    """
    run = _Load(engine, version)
    deadline = time.perf_counter() + seconds
    async with asyncio.TaskGroup() as tg:
        tasks = [tg.create_task(run.worker(i, deadline)) for i in range(workers)]
        second = 0
        while not all(task.done() for task in tasks):
            await asyncio.sleep(1)
            second += 1
            run.flush(second, stopped=all(task.done() for task in tasks))
    return run.result


# --- Часть 4: учения по failover ------------------------------------------------------------------------------------


async def ledger_write(engine: AsyncEngine, acked_file: Path, *, seconds: float) -> None:
    """Писать по одной строке и записывать в файл номера, которые PostgreSQL ПОДТВЕРДИЛ. Обрывы переживает."""
    async with engine.connect() as conn:
        next_id = int(await conn.scalar(text("SELECT coalesce(max(id), 0) + 1 FROM ledger")) or 1)
    first, acked, down_since, worst_ms = next_id, 0, None, 0.0
    deadline = time.perf_counter() + seconds
    with acked_file.open("w") as out:
        while time.perf_counter() < deadline:
            started = time.perf_counter()
            try:
                async with asyncio.timeout(2), engine.begin() as conn:
                    await conn.execute(text("INSERT INTO ledger (id) VALUES (:id)"), {"id": next_id})
            except (DBAPIError, OSError, TimeoutError) as e:
                if down_since is None:
                    down_since = started
                    echo(f"запись недоступна: {describe_error(e)}")
                await asyncio.sleep(0.1)
            else:
                out.write(f"{next_id}\n")
                out.flush()
                acked += 1
                worst_ms = max(worst_ms, (time.perf_counter() - started) * 1000)
                if down_since is not None:
                    echo(f"запись восстановлена через {time.perf_counter() - down_since:.1f} s")
                    down_since = None
            next_id += 1
            await asyncio.sleep(0.002)
    echo(f"попыток {next_id - first}, подтверждено {acked}, худшая успешная запись {worst_ms:.0f} ms")


async def ledger_verify(conn: AsyncConnection, acked_file: Path) -> tuple[int, list[int]]:
    """Сколько подтверждённых записей есть в файле и каких из них нет в базе."""
    acked = [int(line) for line in acked_file.read_text().split()]  # noqa: ASYNC240
    result = await conn.execute(
        text("SELECT a FROM unnest(CAST(:ids AS bigint[])) AS a WHERE NOT EXISTS (SELECT FROM ledger WHERE id = a)"),
        {"ids": acked},
    )
    return len(acked), sorted(result.scalars())


# --- Общее ----------------------------------------------------------------------------------------------------------


async def replication_status(admin: AsyncEngine) -> list[str]:
    async with admin.connect() as conn:
        rows = (
            await conn.execute(
                text("""
                    SELECT application_name, state, sync_state,
                           pg_size_pretty(pg_wal_lsn_diff(pg_current_wal_lsn(), sent_lsn))   AS not_sent,
                           pg_size_pretty(pg_wal_lsn_diff(pg_current_wal_lsn(), flush_lsn))  AS not_flushed,
                           pg_size_pretty(pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn)) AS not_replayed,
                           replay_lag
                    FROM pg_stat_replication
                """)
            )
        ).all()
        slots = (
            await conn.execute(
                text("""
                    SELECT slot_name, active, wal_status,
                           pg_size_pretty(pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn)) AS retained
                    FROM pg_replication_slots
                """)
            )
        ).all()
    lines = [" | ".join(f"{k}={v}" for k, v in row._mapping.items()) for row in rows] or ["реплик нет"]
    return lines + [" | ".join(f"{k}={v}" for k, v in row._mapping.items()) for row in slots]


async def timed(name: str, step: Callable[[], Awaitable[object]]) -> None:
    started = time.perf_counter()
    result = await step()
    suffix = f" → {result}" if result is not None else ""
    echo(f"{name}: {time.perf_counter() - started:.1f} s{suffix}")
