from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID

from checkout_app.application.cancel_order import CancelOrder, CancelOrderHandler
from checkout_app.application.get_order import GetOrderHandler
from checkout_app.application.place_order import PlaceOrder, PlaceOrderHandler
from checkout_app.domain.catalog import Product
from checkout_app.domain.money import Money, Percent
from checkout_app.domain.order import CartItem, Order
from checkout_app.domain.promotion import Promotion
from checkout_tests.unit.fakes import (
    FakeClock,
    FakeRecordingNotifier,
    FakeUnitOfWork,
    InMemoryStorage,
    sequential_ids,
)

NOW = datetime(2026, 1, 1, 12, tzinfo=UTC)
CUSTOMER_ID = UUID(int=1_000)
EMAIL = "buyer@example.com"
SKU_A, SKU_B = "SKU-A", "SKU-B"
PROMO = "SALE10"


def make_storage() -> InMemoryStorage:
    return InMemoryStorage(
        products={
            SKU_A: Product(SKU_A, Money(100_000), 5),
            SKU_B: Product(SKU_B, Money(50_000), 1),
        },
        promotions={
            PROMO: Promotion(
                code=PROMO,
                percent=Percent(10),
                min_subtotal=Money.zero(),
                max_discount=Money(1_000_000),
                valid_until=NOW + timedelta(days=7),
                max_uses=100,
                used_count=0,
            ),
        },
    )


@dataclass
class World:
    storage: InMemoryStorage = field(default_factory=make_storage)
    clock: FakeClock = field(default_factory=lambda: FakeClock(NOW))
    new_id: Callable[[], UUID] = field(default_factory=sequential_ids)
    notifier: FakeRecordingNotifier = field(init=False)

    def __post_init__(self) -> None:
        # notifier смотрит в общее хранилище - так видно, закоммичен ли заказ к моменту письма
        self.notifier = FakeRecordingNotifier(self.storage)

    def uow(self) -> FakeUnitOfWork:
        return FakeUnitOfWork(self.storage)

    async def place(
        self,
        items: list[tuple[str, int]],
        *,
        promo_code: str | None = None,
        customer_id: UUID = CUSTOMER_ID,
    ) -> Order:
        handler = PlaceOrderHandler(
            uow_factory=self.uow,
            notifier=self.notifier,
            clock=self.clock,
            new_id=self.new_id,
        )
        command = PlaceOrder(
            customer_id=customer_id,
            email=EMAIL,
            items=[CartItem(sku, quantity) for sku, quantity in items],
            promo_code=promo_code,
        )
        return await handler(command)

    async def cancel(self, order_id: UUID) -> Order:
        return await CancelOrderHandler(uow_factory=self.uow, clock=self.clock)(CancelOrder(order_id=order_id))

    async def get(self, order_id: UUID) -> Order:
        return await GetOrderHandler(uow_factory=self.uow)(order_id)
