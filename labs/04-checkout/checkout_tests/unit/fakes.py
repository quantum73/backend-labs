import copy
import dataclasses
import itertools
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import TracebackType
from typing import TYPE_CHECKING, Self
from uuid import UUID

from checkout_app.application.ports import Clock, ConcurrencyConflictError, NotificationError, Notifier, UnitOfWork
from checkout_app.domain.catalog import Product
from checkout_app.domain.errors import PromoExhaustedError
from checkout_app.domain.order import CartItem, Order, OrderPlaced
from checkout_app.domain.promotion import Promotion


@dataclass
class InMemoryStorage:
    products: dict[str, Product] = field(default_factory=dict)
    promotions: dict[str, Promotion] = field(default_factory=dict)
    redemptions: dict[tuple[str, UUID], UUID] = field(default_factory=dict)
    orders: dict[UUID, Order] = field(default_factory=dict)


@dataclass
class FakeProductRepository:
    storage: InMemoryStorage

    async def get_many(self, skus: Collection[str]) -> dict[str, Product]:
        return {sku: self.storage.products[sku] for sku in skus if sku in self.storage.products}

    async def reserve(self, items: Sequence[CartItem]) -> None:
        sku_to_stock_map: dict[str, int] = {}
        for item in items:
            product = self.storage.products[item.sku]
            product.ensure_available(item.quantity)
            sku_to_stock_map[item.sku] = product.stock - item.quantity

        for sku, new_stock in sku_to_stock_map.items():
            product = self.storage.products[sku]
            updated_product = dataclasses.replace(product, stock=new_stock)
            self.storage.products[sku] = updated_product

    async def release(self, items: Sequence[CartItem]) -> None:
        for item in items:
            product = self.storage.products[item.sku]
            updated_product = dataclasses.replace(product, stock=product.stock + item.quantity)
            self.storage.products[item.sku] = updated_product


@dataclass
class FakePromotionRepository:
    shared: InMemoryStorage
    working: InMemoryStorage

    async def get(self, code: str) -> Promotion | None:
        return self.working.promotions.get(code)

    async def is_redeemed_by(self, code: str, customer_id: UUID) -> bool:
        return self.working.redemptions.get((code, customer_id)) is not None

    async def redeem(self, code: str, customer_id: UUID, order_id: UUID) -> None:
        promo = self.shared.promotions.get(code) or self.working.promotions[code]
        if promo.used_count >= promo.max_uses:
            raise PromoExhaustedError(code=code)

        updated_promo = dataclasses.replace(promo, used_count=promo.used_count + 1)
        self.working.promotions[code] = updated_promo

        self.working.redemptions[(code, customer_id)] = order_id

    async def release(self, code: str, customer_id: UUID) -> None:
        promo = self.working.promotions[code]
        updated_promo = dataclasses.replace(promo, used_count=promo.used_count - 1)
        self.working.promotions[code] = updated_promo

        self.working.redemptions.pop((code, customer_id), None)


@dataclass
class FakeOrderRepository:
    shared: InMemoryStorage
    working: InMemoryStorage

    async def add(self, order: Order) -> None:
        self.working.orders[order.id] = copy.deepcopy(order)

    async def save(self, order: Order) -> None:
        current = self.shared.orders.get(order.id) or self.working.orders[order.id]
        if current.version != order.version:
            raise ConcurrencyConflictError(order_id=order.id)

        stored = copy.deepcopy(order)
        stored.version += 1
        self.working.orders[order.id] = stored

    async def get(self, order_id: UUID) -> Order | None:
        order = self.working.orders.get(order_id)
        if order is not None:
            return copy.deepcopy(order)
        return None


@dataclass
class FakeUnitOfWork:
    shared: InMemoryStorage
    _working: InMemoryStorage | None = field(default=None, init=False)

    @property
    def products(self) -> FakeProductRepository:
        return FakeProductRepository(self._transaction())

    @property
    def promotions(self) -> FakePromotionRepository:
        return FakePromotionRepository(shared=self.shared, working=self._transaction())

    @property
    def orders(self) -> FakeOrderRepository:
        return FakeOrderRepository(shared=self.shared, working=self._transaction())

    def _transaction(self) -> InMemoryStorage:
        if self._working is None:
            raise RuntimeError("FakeUnitOfWork is used outside 'async with'")
        return self._working

    async def __aenter__(self) -> Self:
        self._working = copy.deepcopy(self.shared)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._working = None

    async def commit(self) -> None:
        committed = copy.deepcopy(self._transaction())
        self.shared.products = committed.products
        self.shared.promotions = committed.promotions
        self.shared.redemptions = committed.redemptions
        self.shared.orders = committed.orders


@dataclass
class FakeClock:
    now_snapshot: datetime

    def now(self) -> datetime:
        return self.now_snapshot

    def advance(self, delta: timedelta) -> None:
        self.now_snapshot += delta


@dataclass(frozen=True, slots=True)
class FakeRecordingNotifierCall:
    event: OrderPlaced
    order_committed: bool


@dataclass
class FakeRecordingNotifier:
    storage: InMemoryStorage
    fail: bool = False
    sent: list[FakeRecordingNotifierCall] = field(default_factory=list)

    async def order_placed(self, event: OrderPlaced) -> None:
        if self.fail:
            raise NotificationError

        self.sent.append(
            FakeRecordingNotifierCall(
                event=event,
                order_committed=self._order_committed(event.order_id),
            )
        )

    def _order_committed(self, order_id: UUID) -> bool:
        return order_id in self.storage.orders


def sequential_ids() -> Callable[[], UUID]:
    counter = itertools.count(1)
    return lambda: UUID(int=next(counter))


if TYPE_CHECKING:
    _uow: UnitOfWork = FakeUnitOfWork(InMemoryStorage())
    _clock: Clock = FakeClock(datetime.min.replace(tzinfo=UTC))
    _notifier: Notifier = FakeRecordingNotifier(InMemoryStorage())
