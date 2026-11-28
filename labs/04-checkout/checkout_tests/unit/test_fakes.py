from datetime import UTC, datetime, timedelta

import pytest

from checkout_app.domain.catalog import Product
from checkout_app.domain.errors import InsufficientStockError
from checkout_app.domain.money import Money
from checkout_app.domain.order import CartItem
from checkout_tests.unit.fakes import FakeClock, FakeUnitOfWork, InMemoryStorage, sequential_ids


def _storage() -> InMemoryStorage:
    return InMemoryStorage(
        products={
            "A": Product("A", Money(100), 5),
            "B": Product("B", Money(100), 1),
        }
    )


@pytest.mark.asyncio
async def test_uow_without_commit_discards_changes() -> None:
    storage = _storage()

    async with FakeUnitOfWork(storage) as uow:
        await uow.products.reserve([CartItem("A", 2)])
        assert (await uow.products.get_many(["A"]))["A"].stock == 3

    assert storage.products["A"].stock == 5


@pytest.mark.asyncio
async def test_uow_commit_publishes_changes() -> None:
    storage = _storage()

    async with FakeUnitOfWork(storage) as uow:
        await uow.products.reserve([CartItem("A", 2)])
        await uow.commit()

    assert storage.products["A"].stock == 3


@pytest.mark.asyncio
async def test_uow_exception_after_commit_keeps_committed_part_only() -> None:
    storage = _storage()

    async def reserve_commit_reserve_fail() -> None:
        async with FakeUnitOfWork(storage) as uow:
            await uow.products.reserve([CartItem("A", 1)])
            await uow.commit()
            await uow.products.reserve([CartItem("A", 1)])
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        await reserve_commit_reserve_fail()

    assert storage.products["A"].stock == 4


@pytest.mark.asyncio
async def test_uow_outside_context_fails_loudly() -> None:
    uow = FakeUnitOfWork(_storage())
    with pytest.raises(RuntimeError, match="outside"):
        _ = uow.products


@pytest.mark.asyncio
async def test_reserve_is_all_or_nothing() -> None:
    storage = _storage()

    async with FakeUnitOfWork(storage) as uow:
        with pytest.raises(InsufficientStockError) as err:
            await uow.products.reserve([CartItem("A", 2), CartItem("B", 2)])

        assert (await uow.products.get_many(["A"]))["A"].stock == 5  # A не списан, хотя шёл первым
        await uow.commit()

    assert (err.value.sku, err.value.requested, err.value.available) == ("B", 2, 1)
    assert storage.products["A"].stock == 5


@pytest.mark.asyncio
async def test_get_many_skips_unknown_sku() -> None:
    async with FakeUnitOfWork(_storage()) as uow:
        assert set(await uow.products.get_many(["A", "NOPE"])) == {"A"}


def test_clock_advance_moves_time() -> None:
    clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))

    clock.advance(timedelta(minutes=31))

    assert clock.now() == datetime(2026, 1, 1, 0, 31, tzinfo=UTC)


def test_sequential_ids_are_independent_per_call() -> None:
    first, second = sequential_ids(), sequential_ids()
    assert first() == second()
    assert first() != first()
