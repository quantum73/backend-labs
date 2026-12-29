"""Замеры: латентность пяти запросов, EXPLAIN, конкурентный резерв, стоимость вставки.

Инструмент дан готовым: в лабе ты не пишешь бенчмарк, а пользуешься им и читаешь цифры.
"""

import asyncio
import functools
import random
import statistics
import sys
import time
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from pgperf_app import inventory, queries

QUERY_NAMES = ("q1", "q2", "q3", "q4", "q5")
REGIONS = ("msk", "spb", "kzn", "ekb", "nsk", "krd", "nnv", "smr")


def echo(line: str = "") -> None:
    sys.stdout.write(line + "\n")


@dataclass(frozen=True, slots=True)
class Shape:
    """Форма данных, из которой выбираются параметры запросов."""

    customers: int
    sellers: int
    orders: int
    first_at: datetime
    last_at: datetime


async def read_shape(conn: AsyncConnection) -> Shape:
    customers = (await conn.execute(text("SELECT max(id) FROM customers"))).scalar_one()
    sellers = (await conn.execute(text("SELECT max(id) FROM sellers"))).scalar_one()
    orders = (await conn.execute(text("SELECT count(*) FROM orders"))).scalar_one()
    first_at, last_at = (await conn.execute(text("SELECT min(created_at), max(created_at) FROM orders"))).one()
    return Shape(customers, sellers, orders, first_at, last_at)


type Call = Callable[[AsyncConnection], Awaitable[object]]


BIG_SELLERS = 20  # у первых продавцов больше всего заказов: у seller 1 около 1% всех
BIG_SELLER_SHARE = 0.5


def _seller(rng: random.Random, shape: Shape) -> int:
    """Половина запросов — к крупным продавцам, половина — к случайным."""
    if rng.random() < BIG_SELLER_SHARE:
        return rng.randint(1, min(BIG_SELLERS, shape.sellers))
    return rng.randint(1, shape.sellers)


def _month(rng: random.Random, shape: Shape) -> tuple[datetime, datetime]:
    span = (shape.last_at - shape.first_at) - timedelta(days=30)
    since = shape.first_at + timedelta(seconds=rng.uniform(0, span.total_seconds()))
    return since, since + timedelta(days=30)


async def build_calls(conn: AsyncConnection, name: str, shape: Shape, count: int, rng: random.Random) -> list[Call]:
    """`count` вызовов запроса `name` со случайными, но воспроизводимыми параметрами."""
    match name:
        case "q1":
            ids = [rng.randint(1, shape.customers) for _ in range(count)]
            return [functools.partial(queries.customer_orders, customer_id=i) for i in ids]
        case "q2":
            ids = [_seller(rng, shape) for _ in range(count)]
            return [functools.partial(queries.seller_paid_queue, seller_id=i) for i in ids]
        case "q3":
            args = [(_seller(rng, shape), *_month(rng, shape)) for _ in range(count)]
            return [functools.partial(queries.seller_revenue, seller_id=s, since=a, until=b) for s, a, b in args]
        case "q4":
            max_depth = max(0, min(1_000_000, shape.orders - 100))
            depths = [rng.randint(0, max_depth) for _ in range(count)]
            cursors = await queries.admin_feed_cursors_at(conn, depths)  # не входит в замер
            return [functools.partial(queries.admin_feed, cursor=cur) for cur in cursors]
        case "q5":
            regions = [rng.choice(REGIONS) for _ in range(count)]
            return [functools.partial(queries.region_latest_orders, region=r) for r in regions]
    raise ValueError(f"unknown query {name}")


@dataclass(frozen=True, slots=True)
class Stats:
    name: str
    count: int
    p50: float
    p95: float
    p99: float
    max: float

    @classmethod
    def of(cls, name: str, samples_ms: Sequence[float]) -> Stats:
        cuts = statistics.quantiles(samples_ms, n=100, method="inclusive")
        return cls(name, len(samples_ms), cuts[49], cuts[94], cuts[98], max(samples_ms))


async def bench_queries(engine: AsyncEngine, names: Sequence[str], *, iterations: int, warmup: int) -> list[Stats]:
    rng = random.Random(42)  # noqa: S311 — воспроизводимые параметры, не криптография
    results = []
    async with engine.connect() as conn:
        shape = await read_shape(conn)
        for name in names:
            calls = await build_calls(conn, name, shape, warmup + iterations, rng)
            samples = []
            for i, call in enumerate(calls):
                started = time.perf_counter()
                await call(conn)
                if i >= warmup:
                    samples.append((time.perf_counter() - started) * 1000)
            await conn.rollback()  # не держим снимок открытым между запросами
            results.append(Stats.of(name, samples))
    return results


def print_stats(results: Sequence[Stats]) -> None:
    echo(f"{'query':<6} {'n':>5} {'p50, ms':>10} {'p95, ms':>10} {'p99, ms':>10} {'max, ms':>10}")
    for s in results:
        echo(f"{s.name:<6} {s.count:>5} {s.p50:>10.2f} {s.p95:>10.2f} {s.p99:>10.2f} {s.max:>10.2f}")


# Параметры для EXPLAIN: «тяжёлые» случаи — крупный продавец, глубокая страница.
EXPLAIN_DEPTH = 100_000


async def explain_sample(conn: AsyncConnection, name: str) -> Call:
    match name:
        case "q1":
            return lambda c: queries.customer_orders(c, 4242)
        case "q2":
            return lambda c: queries.seller_paid_queue(c, 1)
        case "q3":
            since = datetime.fromisoformat("2026-10-01T00:00:00+00:00")
            return lambda c: queries.seller_revenue(c, 1, since=since, until=since + timedelta(days=31))
        case "q4":
            (cursor,) = await queries.admin_feed_cursors_at(conn, [EXPLAIN_DEPTH])
            return lambda c: queries.admin_feed(c, cursor=cursor)
        case "q5":
            return lambda c: queries.region_latest_orders(c, "kzn")
    raise ValueError(f"unknown query {name}")


async def explain(engine: AsyncEngine, name: str) -> list[str]:
    """Выполнить запрос с образцовыми параметрами и показать EXPLAIN (ANALYZE, BUFFERS) каждого SQL, что он отправил."""
    captured: list[tuple[str, object]] = []

    def capture(_conn: object, _cursor: object, statement: str, parameters: object, *_: object) -> None:
        if not statement.lstrip().upper().startswith("EXPLAIN"):
            captured.append((statement, parameters))

    lines: list[str] = []
    async with engine.connect() as conn:
        call = await explain_sample(conn, name)
        event.listen(engine.sync_engine, "before_cursor_execute", capture)
        try:
            await call(conn)
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", capture)
        for statement, parameters in captured:
            result = await conn.exec_driver_sql(f"EXPLAIN (ANALYZE, BUFFERS) {statement}", parameters)  # type: ignore[arg-type]
            lines.extend([statement.strip(), f"-- parameters: {parameters}", *(row[0] for row in result), ""])
        await conn.rollback()
    return lines


# --- Часть 3: резерв одного «горячего» остатка из многих задач сразу ---


@dataclass(frozen=True, slots=True)
class ContentionReport:
    strategy: str
    tasks: int
    concurrency: int
    stock: int
    succeeded: int
    out_of_stock: int
    errors: dict[str, int]
    final_quantity: int
    elapsed_s: float
    p50_ms: float
    p95_ms: float

    @property
    def correct(self) -> bool:
        expected = min(self.tasks, self.stock)
        return self.succeeded == expected and self.final_quantity == self.stock - expected and not self.errors


async def contention(
    engine: AsyncEngine, strategy: str, *, tasks: int, concurrency: int, stock: int
) -> ContentionReport:
    """`tasks` резервов по 1 штуке одного остатка `stock`, не больше `concurrency` одновременно.

    engine нужен с пулом не меньше `concurrency`, иначе задачи ждут соединение, а не друг друга.
    """
    reserve = inventory.RESERVE_STRATEGIES[strategy]
    async with engine.begin() as conn:
        stock_id = (
            await conn.execute(
                text("INSERT INTO stock (sku, warehouse, quantity) VALUES (:sku, 'bench', :q) RETURNING id"),
                {"sku": f"bench-{uuid.uuid4()}", "q": stock},
            )
        ).scalar_one()

    async def warm() -> None:
        async with engine.connect() as c:
            await c.execute(text("SELECT 1"))

    await asyncio.gather(*(warm() for _ in range(concurrency)))  # соединения открыты заранее: гонка честная

    gate = asyncio.Semaphore(concurrency)
    latencies: list[float] = []
    outcomes: Counter[str] = Counter()

    async def one() -> None:
        async with gate:
            started = time.perf_counter()
            try:
                await reserve(engine, stock_id, 1)
                outcomes["ok"] += 1
            except inventory.OutOfStockError:
                outcomes["out_of_stock"] += 1
            except Exception as exc:  # отчёт должен показать любую ошибку, а не упасть на первой
                outcomes[type(exc).__name__] += 1
            latencies.append((time.perf_counter() - started) * 1000)

    started = time.perf_counter()
    await asyncio.gather(*(one() for _ in range(tasks)))
    elapsed = time.perf_counter() - started

    async with engine.connect() as conn:
        final = (await conn.execute(text("SELECT quantity FROM stock WHERE id = :id"), {"id": stock_id})).scalar_one()
    cuts = statistics.quantiles(latencies, n=100, method="inclusive")
    errors = {k: v for k, v in outcomes.items() if k not in {"ok", "out_of_stock"}}
    return ContentionReport(
        strategy,
        tasks,
        concurrency,
        stock,
        outcomes["ok"],
        outcomes["out_of_stock"],
        errors,
        final,
        elapsed,
        cuts[49],
        cuts[94],
    )


# --- Часть 4: сколько стоит вставка при текущем наборе индексов ---


@dataclass(frozen=True, slots=True)
class WriteReport:
    rows: int
    elapsed_s: float
    wal_bytes: int
    indexes: list[tuple[str, str]]


WRITE_BENCH_INSERT = text("""
    INSERT INTO orders (customer_id, seller_id, status, created_at, total_kopecks, delivery_address)
    SELECT 1 + floor(random() * :customers)::bigint,
           1 + floor(:sellers * random() ^ 2)::bigint,
           CASE WHEN random() < 0.3 THEN 'created' ELSE 'paid' END,
           CAST(:start AS timestamptz) + make_interval(secs => i),
           10000 + floor(random() * 5000000)::bigint,
           'write-bench'
    FROM generate_series(1, :rows) AS i
""")


async def write_bench(engine: AsyncEngine, *, rows: int) -> WriteReport:
    """Вставить `rows` новых заказов одной командой и откатить. Время и объём WAL — цена всех индексов orders."""
    async with engine.connect() as conn:
        shape = await read_shape(conn)
        indexes = [
            (name, size)
            for name, size in await conn.execute(
                text(
                    "SELECT indexrelid::regclass::text, pg_size_pretty(pg_relation_size(indexrelid)) "
                    "FROM pg_index WHERE indrelid = 'orders'::regclass ORDER BY 1"
                )
            )
        ]
        await conn.rollback()
    # После контрольной точки первое изменение каждой страницы пишет в WAL всю страницу (full page write).
    # CHECKPOINT перед замером делает прогоны сравнимыми: каждый платит эту цену полностью.
    async with engine.connect() as conn:
        autocommit = await conn.execution_options(isolation_level="AUTOCOMMIT")
        await autocommit.execute(text("CHECKPOINT"))
    async with engine.connect() as conn, conn.begin() as tx:
        wal_before = (await conn.execute(text("SELECT pg_current_wal_insert_lsn()"))).scalar_one()
        started = time.perf_counter()
        await conn.execute(
            WRITE_BENCH_INSERT,
            {"customers": shape.customers, "sellers": shape.sellers, "start": shape.last_at, "rows": rows},
        )
        elapsed = time.perf_counter() - started
        wal_bytes = (
            await conn.execute(
                text("SELECT pg_wal_lsn_diff(pg_current_wal_insert_lsn(), :before)"), {"before": wal_before}
            )
        ).scalar_one()
        await tx.rollback()
    async with engine.connect() as conn:
        autocommit = await conn.execution_options(isolation_level="AUTOCOMMIT")
        # Убрать откаченные версии, чтобы прогоны были сравнимы. INDEX_CLEANUP ON обязателен: мёртвых версий меньше
        # чем на 2% страниц, и обычный VACUUM оставил бы ссылки на них в индексах (§5 теории).
        await autocommit.execute(text("VACUUM (INDEX_CLEANUP ON) orders"))
    return WriteReport(rows, elapsed, int(wal_bytes), indexes)
