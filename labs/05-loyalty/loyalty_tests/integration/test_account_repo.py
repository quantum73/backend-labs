import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from loyalty_app.db import SqlAccountRepository
from loyalty_app.domain import Allocation
from loyalty_tests.clocks import T0
from loyalty_tests.integration.helpers import rolled_back, visible_to_other_connection

pytestmark = pytest.mark.asyncio


async def test_get_account_by_unknown_customer_is_none(conn: AsyncConnection) -> None:
    repo = SqlAccountRepository(conn)
    assert await repo.get(uuid.uuid4()) is None


async def test_lock_creates_empty_account_and_returns_it_again(conn: AsyncConnection) -> None:
    customer_id = uuid.uuid4()
    repo = SqlAccountRepository(conn)

    first = await repo.lock(customer_id)
    assert first.balance(at=T0) == 0
    first.accrue(operation_id="a1", points=100, at=T0)
    await repo.save(first)

    second = await repo.lock(customer_id)
    assert second.balance(at=T0) == 100


async def test_saved_account_keeps_its_behaviour(conn: AsyncConnection) -> None:
    customer_id = uuid.uuid4()
    repo = SqlAccountRepository(conn)

    account = await repo.lock(customer_id)
    account.accrue(operation_id="a1", points=100, at=T0)
    first = account.spend(operation_id="s1", points=30, at=T0)
    await repo.save(account)

    loaded = await repo.get(customer_id)
    assert loaded is not None
    assert loaded.spend(operation_id="s1", points=30, at=T0) == first == [Allocation("a1", 30)]
    assert loaded.balance(at=T0) == 70


async def test_repository_does_not_commit(engine: AsyncEngine, conn: AsyncConnection) -> None:
    customer_id = uuid.uuid4()
    repo = SqlAccountRepository(conn)

    account = await repo.lock(customer_id)
    account.accrue(operation_id="a1", points=100, at=T0)
    await repo.save(account)

    assert not await visible_to_other_connection(engine, customer_id)


async def test_rollback_isolation_leaves_no_rows(engine: AsyncEngine) -> None:
    customer_id = uuid.uuid4()
    async with rolled_back(engine) as connection:
        repo = SqlAccountRepository(connection)
        account = await repo.lock(customer_id)
        account.accrue(operation_id="a1", points=100, at=T0)
        await repo.save(account)

    assert not await visible_to_other_connection(engine, customer_id)
