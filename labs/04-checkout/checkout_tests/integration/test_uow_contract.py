import itertools
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta

import pytest
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from checkout_app.adapters.sql.tables import products, promo_codes
from checkout_app.adapters.sql.uow import SqlUnitOfWork
from checkout_app.application.ports import ConcurrencyConflictError, UnitOfWork
from checkout_app.domain.catalog import Product
from checkout_app.domain.errors import InsufficientStockError, PromoExhaustedError
from checkout_app.domain.money import Money, Percent
from checkout_app.domain.order import CartItem, OrderStatus
from checkout_app.domain.promotion import Promotion
from checkout_tests.integration.helpers import CREATED_AT, make_order
from checkout_tests.unit.fakes import FakeUnitOfWork, InMemoryStorage


@dataclass
class Backend:
    uow: Callable[[], UnitOfWork]
    add_product: Callable[[int, int], Awaitable[str]]
    add_promo: Callable[[int, int], Awaitable[str]]  # (max_uses, used_count) -> code


@pytest.fixture(params=["fake", "sql"])
def backend(request: pytest.FixtureRequest) -> Backend:
    prefix, counter = uuid.uuid4().hex[:8].upper(), itertools.count(1)

    def next_sku() -> str:
        return f"SKU-{prefix}-{next(counter):03d}"

    def next_code() -> str:
        return f"PROMO-{prefix}-{next(counter):03d}"

    if request.param == "fake":
        storage = InMemoryStorage()

        async def add_fake_product(price: int, stock: int) -> str:
            sku = next_sku()
            storage.products[sku] = Product(sku, Money(price), stock)
            return sku

        async def add_fake_promo(max_uses: int, used_count: int) -> str:
            code = next_code()
            storage.promotions[code] = Promotion(
                code=code,
                percent=Percent(10),
                min_subtotal=Money.zero(),
                max_discount=Money(1_000_000),
                valid_until=CREATED_AT + timedelta(days=7),
                max_uses=max_uses,
                used_count=used_count,
            )
            return code

        return Backend(
            uow=lambda: FakeUnitOfWork(storage),
            add_product=add_fake_product,
            add_promo=add_fake_promo,
        )

    request.getfixturevalue("client")  # схему создаёт lifespan приложения
    db: AsyncEngine = request.getfixturevalue("db")

    async def add_sql_product(price: int, stock: int) -> str:
        sku = next_sku()
        async with db.begin() as conn:
            await conn.execute(insert(products).values(sku=sku, name="Товар", price_kopecks=price, stock=stock))
        return sku

    async def add_sql_promo(max_uses: int, used_count: int) -> str:
        code = next_code()
        async with db.begin() as conn:
            await conn.execute(
                insert(promo_codes).values(
                    code=code,
                    percent_off=10,
                    min_subtotal_kopecks=0,
                    max_discount_kopecks=1_000_000,
                    valid_until=CREATED_AT + timedelta(days=7),
                    max_uses=max_uses,
                    used_count=used_count,
                )
            )
        return code

    return Backend(
        uow=lambda: SqlUnitOfWork(db),
        add_product=add_sql_product,
        add_promo=add_sql_promo,
    )


pytestmark = pytest.mark.asyncio


async def test_reserve_is_all_or_nothing(backend: Backend) -> None:
    product_a = await backend.add_product(100_000, 5)
    product_b = await backend.add_product(100_000, 1)

    async with backend.uow() as uow:
        with pytest.raises(InsufficientStockError) as err:
            await uow.products.reserve([CartItem(product_a, 2), CartItem(product_b, 2)])
        await uow.commit()

    async with backend.uow() as uow:
        stock = {sku: p.stock for sku, p in (await uow.products.get_many([product_a, product_b])).items()}

    assert (err.value.requested, err.value.available) == (2, 1)
    assert err.value.sku == product_b
    assert stock == {product_a: 5, product_b: 1}


async def test_reserve_down_to_zero_is_allowed(backend: Backend) -> None:
    product_a = await backend.add_product(100_000, 3)
    product_b = await backend.add_product(100_000, 1)

    async with backend.uow() as uow:
        await uow.products.reserve([CartItem(product_a, 3)])
        await uow.commit()

    async with backend.uow() as uow:
        stock = {sku: p.stock for sku, p in (await uow.products.get_many([product_a, product_b])).items()}

    assert stock == {product_a: 0, product_b: 1}


async def test_without_commit_order_is_not_saved(backend: Backend) -> None:
    order = make_order(["SKU001", "SKU002"])

    async with backend.uow() as uow:
        await uow.orders.add(order)

    async with backend.uow() as uow:
        assert await uow.orders.get(order.id) is None


async def test_added_order_reads_back_the_same(backend: Backend) -> None:
    order = make_order(["SKU001", "SKU002"])

    async with backend.uow() as uow:
        await uow.orders.add(order)
        await uow.commit()

    async with backend.uow() as uow:
        loaded = await uow.orders.get(order.id)

    assert loaded is not None
    assert loaded is not order  # контракт порта: get возвращает новый объект, а не общий с хранилищем
    assert loaded.id == order.id
    assert loaded.customer_id == order.customer_id
    assert loaded.status == order.status
    assert loaded.email == order.email
    assert loaded.promo_code == order.promo_code
    assert loaded.created_at == order.created_at
    assert loaded.cancelled_at == order.cancelled_at
    assert loaded.pricing == order.pricing
    assert loaded.lines == order.lines


async def test_save_persists_cancellation(backend: Backend) -> None:
    order = make_order(["SKU001", "SKU002"])

    async with backend.uow() as uow:
        await uow.orders.add(order)
        await uow.commit()

    cancelled_at = CREATED_AT + timedelta(minutes=5)
    async with backend.uow() as uow:
        loaded = await uow.orders.get(order.id)
        assert loaded is not None

        loaded.cancel(now=cancelled_at)
        await uow.orders.save(loaded)
        await uow.commit()

    async with backend.uow() as uow:
        loaded = await uow.orders.get(order.id)

    assert loaded is not None
    assert loaded.status == OrderStatus.CANCELLED
    assert loaded.cancelled_at == cancelled_at


async def test_changes_without_save_are_not_persisted(backend: Backend) -> None:
    # Контракт get: объект не общий с хранилищем, изменения попадают туда только через save
    order = make_order(["SKU001"])

    async with backend.uow() as uow:
        await uow.orders.add(order)
        await uow.commit()

    async with backend.uow() as uow:
        loaded = await uow.orders.get(order.id)
        assert loaded is not None
        loaded.cancel(now=CREATED_AT + timedelta(minutes=5))
        await uow.commit()

    async with backend.uow() as uow:
        reloaded = await uow.orders.get(order.id)

    assert reloaded is not None
    assert reloaded.status == OrderStatus.CREATED


async def test_save_with_stale_version_conflicts(backend: Backend) -> None:
    order = make_order(["SKU001"])
    async with backend.uow() as uow:
        await uow.orders.add(order)
        await uow.commit()

    async with backend.uow() as first:
        order_snapshot = await first.orders.get(order.id)  # снапшот до конкурента
        assert order_snapshot is not None

        async with backend.uow() as second:  # конкурент успевает раньше
            fresh = await second.orders.get(order.id)
            assert fresh is not None

            fresh.cancel(now=CREATED_AT + timedelta(minutes=1))
            await second.orders.save(fresh)
            await second.commit()

        order_snapshot.cancel(now=CREATED_AT + timedelta(minutes=2))
        with pytest.raises(ConcurrencyConflictError):
            await first.orders.save(order_snapshot)


async def test_save_increments_version(backend: Backend) -> None:
    order = make_order(["SKU001"])
    async with backend.uow() as uow:
        await uow.orders.add(order)
        await uow.commit()

    async with backend.uow() as uow:
        first = await uow.orders.get(order.id)
        assert first is not None
        assert first.version == 0

        first.cancel(now=CREATED_AT + timedelta(minutes=1))
        await uow.orders.save(first)
        assert first.version == 0

        await uow.commit()

    async with backend.uow() as uow:
        second = await uow.orders.get(order.id)

    assert second is not None
    assert second.version == 1
    assert second.status == OrderStatus.CANCELLED


async def test_redeem_of_last_use_taken_by_concurrent_transaction_fails(backend: Backend) -> None:
    code = await backend.add_promo(1, 0)
    first_customer, second_customer = uuid.uuid4(), uuid.uuid4()

    async with backend.uow() as first:
        promotion = await first.promotions.get(code)
        assert promotion is not None
        assert promotion.used_count == 0

        async with backend.uow() as second:
            await second.promotions.redeem(code, second_customer, uuid.uuid4())
            await second.commit()

        with pytest.raises(PromoExhaustedError) as err:
            await first.promotions.redeem(code, first_customer, uuid.uuid4())

    assert err.value.code == code
    async with backend.uow() as uow:
        stored = await uow.promotions.get(code)
        assert stored is not None
        assert stored.used_count == 1
        assert await uow.promotions.is_redeemed_by(code, second_customer)
        assert not await uow.promotions.is_redeemed_by(code, first_customer)
