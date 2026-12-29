"""Стенд для тестов лабы 7: primary, реплика и PgBouncer в testcontainers, те же скрипты и конфиги, что в compose.

Приёмочные тесты из pgscale_tests/acceptance/ — эталон, их не меняем. Контейнеры поднимаются лениво: тестам части 3
не нужен PgBouncer, тестам части 1 — реплика.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from testcontainers.core.container import DockerContainer
from testcontainers.core.network import Network
from testcontainers.core.wait_strategies import LogMessageWaitStrategy

from pgscale_app import db, migrate

CUSTOMERS, ORDERS = 200, 20_000
IMAGE = "postgres:18-alpine"
READY = "database system is ready to accept"


def url(container: DockerContainer, user: str, database: str = "shop", port: int = 5432) -> str:
    host, mapped = container.get_container_host_ip(), container.get_exposed_port(port)
    return f"postgresql+asyncpg://{user}:{user}@{host}:{mapped}/{database}"


@asynccontextmanager
async def engine_for(url: str, **kwargs: object) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(url, **kwargs)
    try:
        yield engine
    finally:
        await engine.dispose()


async def _prepare(admin_url: str) -> None:
    """Схема, твой roles.sql, данные и твои миграции целиком: тестам частей 1–2 нужна итоговая схема."""
    async with engine_for(admin_url) as admin:
        await db.create_schema(admin)
        await db.apply_roles(admin)
        await db.seed(admin, customers=CUSTOMERS, orders=ORDERS)
        expand, constraints, contract = sorted(db.MIGRATIONS_DIR.glob("0[123]_*.sql"))
        await migrate.apply_migration(admin, expand)
        if db.split_statements(expand.read_text()):
            await migrate.backfill(admin)
        await migrate.apply_migration(admin, constraints)
        await migrate.apply_migration(admin, contract)


@pytest.fixture(scope="session")
def network() -> Iterator[Network]:
    with Network() as network:
        yield network


@pytest.fixture(scope="session")
def primary(network: Network) -> Iterator[DockerContainer]:
    container = (
        DockerContainer(IMAGE)
        .with_env("POSTGRES_PASSWORD", "postgres")
        .with_env("POSTGRES_DB", "shop")
        .with_volume_mapping(str(db.LAB_DIR / "docker" / "init-primary.sh"), "/docker-entrypoint-initdb.d/10-init.sh")
        .with_command("postgres -c max_connections=60 -c fsync=off")
        .with_exposed_ports(5432)
        .with_network(network)
        .with_network_aliases("primary")
        # Во время initdb сервер стартует дважды: первый раз — только для скриптов инициализации.
        .waiting_for(LogMessageWaitStrategy(READY, times=2))
    )
    with container:
        asyncio.run(_prepare(url(container, "postgres")))
        yield container


@pytest.fixture(scope="session")
def replica(network: Network, primary: DockerContainer) -> Iterator[DockerContainer]:
    container = (
        DockerContainer(IMAGE)
        .with_env("PGPASSWORD", "replicator")
        .with_volume_mapping(str(db.LAB_DIR / "docker" / "start-replica.sh"), "/usr/local/bin/start-replica.sh")
        .with_kwargs(user="postgres", entrypoint=["sh", "/usr/local/bin/start-replica.sh"])
        .with_command("-c max_connections=60 -c cluster_name=replica")
        .with_exposed_ports(5432)
        .with_network(network)
        .with_network_aliases("replica")
        .waiting_for(LogMessageWaitStrategy(READY))
    )
    with container:
        yield container


@pytest.fixture(scope="session")
def pooler(network: Network, primary: DockerContainer) -> Iterator[DockerContainer]:
    """PgBouncer с ТВОИМ pgbouncer/pgbouncer.ini."""
    container = (
        DockerContainer("edoburu/pgbouncer:v1.26.2-p0")
        .with_volume_mapping(str(db.LAB_DIR / "pgbouncer"), "/etc/pgbouncer")
        .with_exposed_ports(6432)
        .with_network(network)
        .waiting_for(LogMessageWaitStrategy("process up"))
    )
    with container:
        yield container


@pytest_asyncio.fixture
async def admin(primary: DockerContainer) -> AsyncIterator[AsyncEngine]:
    """Суперпользователь на primary, напрямую."""
    async with engine_for(url(primary, "postgres")) as engine:
        yield engine


@pytest_asyncio.fixture
async def replica_admin(replica: DockerContainer) -> AsyncIterator[AsyncEngine]:
    """Суперпользователь на реплике. После теста воспроизведение WAL всегда включено."""
    async with engine_for(url(replica, "postgres")) as engine:
        yield engine
        async with engine.begin() as conn:
            await conn.execute(text("SELECT pg_wal_replay_resume()"))


@pytest.fixture
def pooler_url(pooler: DockerContainer) -> str:
    return url(pooler, "app", port=6432)


@pytest_asyncio.fixture
async def fresh_db(primary: DockerContainer) -> AsyncIterator[str]:
    """Имя новой базы с исходной схемой и данными, без миграций: для тестов части 3."""
    name = f"m{uuid.uuid4().hex[:12]}"
    async with engine_for(url(primary, "postgres"), isolation_level="AUTOCOMMIT") as server:
        async with server.connect() as conn:
            await conn.execute(text(f"CREATE DATABASE {name}"))
        async with engine_for(url(primary, "postgres", name)) as admin:
            await db.create_schema(admin)
            await db.seed(admin, customers=CUSTOMERS, orders=5000)
        yield name
        async with server.connect() as conn:
            await conn.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
