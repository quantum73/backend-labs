"""`uv run pgperf <команда>` — подготовка данных и замеры лабы 6. `uv run pgperf --help` — список команд."""

import argparse
import asyncio
import time

from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from pgperf_app import bench, db
from pgperf_app.settings import PgPerfSettings


def _engine(**kwargs: int) -> AsyncEngine:
    return create_async_engine(PgPerfSettings().database_url.get_secret_value(), **kwargs)


async def _setup(args: argparse.Namespace) -> None:
    engine = _engine()
    try:
        steps = [
            ("schema", db.create_schema(engine)),
            ("seed", db.seed(engine, sellers=args.sellers, customers=args.customers, orders=args.orders)),
            ("indexes.sql", db.apply_indexes(engine)),
            ("vacuum analyze", db.vacuum_analyze(engine)),
        ]
        for name, step in steps:
            started = time.perf_counter()
            await step
            bench.echo(f"{name}: {time.perf_counter() - started:.1f} s")
    finally:
        await engine.dispose()


async def _indexes(_: argparse.Namespace) -> None:
    engine = _engine()
    try:
        started = time.perf_counter()
        await db.apply_indexes(engine)
        await db.vacuum_analyze(engine)
        bench.echo(f"indexes.sql + vacuum analyze: {time.perf_counter() - started:.1f} s")
    finally:
        await engine.dispose()


async def _bench(args: argparse.Namespace) -> None:
    engine = _engine()
    try:
        names = args.queries.split(",")
        bench.print_stats(await bench.bench_queries(engine, names, iterations=args.iterations, warmup=args.warmup))
    finally:
        await engine.dispose()


async def _explain(args: argparse.Namespace) -> None:
    engine = _engine()
    try:
        for line in await bench.explain(engine, args.query):
            bench.echo(line)
    finally:
        await engine.dispose()


async def _contention(args: argparse.Namespace) -> None:
    engine = _engine(pool_size=args.concurrency, max_overflow=0)
    try:
        r = await bench.contention(
            engine, args.strategy, tasks=args.tasks, concurrency=args.concurrency, stock=args.stock
        )
    finally:
        await engine.dispose()
    bench.echo(f"strategy={r.strategy} tasks={r.tasks} concurrency={r.concurrency} stock={r.stock}")
    bench.echo(f"succeeded={r.succeeded} out_of_stock={r.out_of_stock} errors={r.errors} final={r.final_quantity}")
    bench.echo(
        f"elapsed={r.elapsed_s:.2f} s  throughput={r.tasks / r.elapsed_s:.0f}/s  p50={r.p50_ms:.1f} ms  "
        f"p95={r.p95_ms:.1f} ms"
    )
    bench.echo("CORRECT" if r.correct else "WRONG: остаток или число успешных резервов не сходится")


async def _write_bench(args: argparse.Namespace) -> None:
    engine = _engine()
    try:
        r = await bench.write_bench(engine, rows=args.rows)
    finally:
        await engine.dispose()
    bench.echo(f"indexes on orders ({len(r.indexes)}): " + ", ".join(f"{n} {s}" for n, s in r.indexes))
    bench.echo(
        f"inserted {r.rows} rows in {r.elapsed_s:.2f} s: {r.rows / r.elapsed_s:.0f} rows/s, "
        f"WAL {r.wal_bytes / 2**20:.0f} MiB ({r.wal_bytes / r.rows:.0f} B/row)"
    )


def main() -> None:
    parser = argparse.ArgumentParser(prog="pgperf", description=__doc__)
    sub = parser.add_subparsers(required=True)

    p = sub.add_parser("setup", help="пересоздать схему, сгенерировать данные, применить indexes.sql, VACUUM ANALYZE")
    p.add_argument("--sellers", type=int, default=10_000)
    p.add_argument("--customers", type=int, default=200_000)
    p.add_argument("--orders", type=int, default=10_000_000)
    p.set_defaults(run=_setup)

    p = sub.add_parser("indexes", help="применить sql/indexes.sql к существующим данным, затем VACUUM ANALYZE")
    p.set_defaults(run=_indexes)

    p = sub.add_parser("bench", help="латентность запросов: p50/p95/p99 по случайным параметрам")
    p.add_argument("--queries", default=",".join(bench.QUERY_NAMES))
    p.add_argument("--iterations", type=int, default=100)
    p.add_argument("--warmup", type=int, default=10)
    p.set_defaults(run=_bench)

    p = sub.add_parser("explain", help="EXPLAIN (ANALYZE, BUFFERS) запроса на тяжёлых параметрах")
    p.add_argument("query", choices=bench.QUERY_NAMES)
    p.set_defaults(run=_explain)

    p = sub.add_parser("contention", help="часть 3: много одновременных резервов одного остатка")
    p.add_argument("--strategy", default="naive")
    p.add_argument("--tasks", type=int, default=200)
    p.add_argument("--concurrency", type=int, default=20)
    p.add_argument("--stock", type=int, default=100)
    p.set_defaults(run=_contention)

    p = sub.add_parser("write-bench", help="часть 4: скорость вставки в orders при текущих индексах")
    p.add_argument("--rows", type=int, default=100_000)
    p.set_defaults(run=_write_bench)

    args = parser.parse_args()
    asyncio.run(args.run(args))
