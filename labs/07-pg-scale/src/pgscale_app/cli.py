"""`uv run pgscale <команда>` — стенд и замеры лабы 7. `uv run pgscale --help` — список команд."""

import argparse
import asyncio
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from pgscale_app import db, migrate, tools
from pgscale_app.routing import ReadRouter
from pgscale_app.settings import PgScaleSettings

settings = PgScaleSettings()
ACKED_FILE = Path("acked.txt")


def _admin() -> AsyncEngine:
    return create_async_engine(settings.admin_url.get_secret_value())


async def _setup(args: argparse.Namespace) -> None:
    admin = _admin()
    try:
        await tools.timed("schema", lambda: db.create_schema(admin))
        await tools.timed("roles.sql", lambda: db.apply_roles(admin))
        await tools.timed("seed", lambda: db.seed(admin, customers=args.customers, orders=args.orders))
    finally:
        await admin.dispose()


async def _roles(_: argparse.Namespace) -> None:
    admin = _admin()
    try:
        await tools.timed("roles.sql", lambda: db.apply_roles(admin))
    finally:
        await admin.dispose()


async def _status(_: argparse.Namespace) -> None:
    admin = _admin()
    try:
        for line in await tools.replication_status(admin):
            tools.echo(line)
    finally:
        await admin.dispose()


async def _storm(args: argparse.Namespace) -> None:
    url = settings.app_direct_url if args.target == "direct" else settings.app_url
    dsn = url.get_secret_value().replace("+asyncpg", "")
    r = await tools.storm(dsn, clients=args.clients, seconds=args.seconds, think_ms=args.think_ms)
    tools.echo(f"target={args.target} clients={r.clients} connected={r.connected}")
    tools.echo(
        f"transactions={r.transactions} ({r.transactions / r.elapsed_s:.0f}/s)  "
        f"p50={tools.percentile(r.latencies_ms, 0.5):.1f} ms  p95={tools.percentile(r.latencies_ms, 0.95):.1f} ms  "
        f"p99={tools.percentile(r.latencies_ms, 0.99):.1f} ms"
    )
    for error, n in r.errors.most_common():
        tools.echo(f"  {n}x {error}")


async def _stale(args: argparse.Namespace) -> None:
    primary = db.make_engine(settings.app_url.get_secret_value())
    replica = db.make_engine(settings.app_ro_url.get_secret_value())
    try:
        r = await tools.stale_reads(primary, ReadRouter(primary, replica), seconds=args.seconds)
    finally:
        await primary.dispose()
        await replica.dispose()
    tools.echo(
        f"reads={r.reads} stale={r.stale} ({r.stale / max(r.reads, 1):.1%})  "
        f"from_replica={r.from_replica / max(r.reads, 1):.0%}  "
        f"p50={tools.percentile(r.latencies_ms, 0.5):.1f} ms  p95={tools.percentile(r.latencies_ms, 0.95):.1f} ms"
    )


async def _load(args: argparse.Namespace) -> None:
    engine = db.make_engine(settings.app_url.get_secret_value())
    try:
        r = await tools.load(engine, seconds=args.seconds, version=args.version)
    finally:
        await engine.dispose()
    tools.echo(
        f"ИТОГО: ops={r.operations} errors={r.errors.total()}  p99={tools.percentile(r.latencies_ms, 0.99):.1f} ms  "
        f"max={max(r.latencies_ms, default=0):.0f} ms"
    )
    for error, n in r.errors.most_common():
        tools.echo(f"  {n}x {error}")


async def _migrate(args: argparse.Namespace) -> None:
    admin = _admin()
    try:
        for path in sorted(db.MIGRATIONS_DIR.glob(f"{args.step}_*.sql")):
            await tools.timed(path.name, lambda path=path: migrate.apply_migration(admin, path))  # type: ignore[misc]
    finally:
        await admin.dispose()


async def _backfill(args: argparse.Namespace) -> None:
    admin = _admin()
    try:
        await tools.timed("backfill", lambda: migrate.backfill(admin, batch_size=args.batch_size))
    finally:
        await admin.dispose()


async def _ledger_write(args: argparse.Namespace) -> None:
    engine = db.make_engine(settings.app_url.get_secret_value(), pool_size=1)
    try:
        await tools.ledger_write(engine, ACKED_FILE, seconds=args.seconds)
    finally:
        await engine.dispose()


async def _ledger_verify(_: argparse.Namespace) -> None:
    engine = db.make_engine(settings.app_url.get_secret_value(), pool_size=1)
    try:
        async with engine.connect() as conn:
            total, lost = await tools.ledger_verify(conn, ACKED_FILE)
    finally:
        await engine.dispose()
    tools.echo(f"подтверждено клиенту {total}, потеряно {len(lost)}" + (f": {lost[0]}…{lost[-1]}" if lost else ""))


def main() -> None:
    parser = argparse.ArgumentParser(prog="pgscale", description=__doc__)
    sub = parser.add_subparsers(required=True)

    p = sub.add_parser("setup", help="пересоздать схему, применить roles.sql, сгенерировать данные")
    p.add_argument("--customers", type=int, default=100_000)
    p.add_argument("--orders", type=int, default=5_000_000)
    p.set_defaults(run=_setup)

    p = sub.add_parser("roles", help="часть 1: применить sql/roles.sql")
    p.set_defaults(run=_roles)

    p = sub.add_parser("status", help="реплика и слоты: отставание в байтах и времени")
    p.set_defaults(run=_status)

    p = sub.add_parser("storm", help="часть 1: наплыв клиентов, короткие транзакции")
    p.add_argument("target", choices=["direct", "pooler"])
    p.add_argument("--clients", type=int, default=200)
    p.add_argument("--seconds", type=float, default=10)
    p.add_argument("--think-ms", type=float, default=50, help="пауза клиента между транзакциями")
    p.set_defaults(run=_storm)

    p = sub.add_parser("stale-reads", help="часть 2: доля чтений, которые не видят собственную запись")
    p.add_argument("--seconds", type=float, default=10)
    p.set_defaults(run=_stale)

    p = sub.add_parser("load", help="часть 3: нагрузка во время миграции")
    p.add_argument("--version", choices=["v1", "v2", "mixed"], default="v1")
    p.add_argument("--seconds", type=float, default=60)
    p.set_defaults(run=_load)

    p = sub.add_parser("migrate", help="часть 3: применить migrations/<шаг>_*.sql")
    p.add_argument("step", choices=["00", "01", "02", "03"])
    p.set_defaults(run=_migrate)

    p = sub.add_parser("backfill", help="часть 3: перенести старые строки пачками")
    p.add_argument("--batch-size", type=int, default=10_000)
    p.set_defaults(run=_backfill)

    p = sub.add_parser("ledger-write", help="часть 4: писать и запоминать подтверждённые записи (acked.txt)")
    p.add_argument("--seconds", type=float, default=30)
    p.set_defaults(run=_ledger_write)

    p = sub.add_parser("ledger-verify", help="часть 4: все ли подтверждённые записи на месте")
    p.set_defaults(run=_ledger_verify)

    args = parser.parse_args()
    asyncio.run(args.run(args))
