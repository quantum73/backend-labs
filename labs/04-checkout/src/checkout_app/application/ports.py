import datetime
import uuid
from collections.abc import Collection, Sequence
from types import TracebackType
from typing import Protocol, Self

from checkout_app.application.errors import ApplicationError
from checkout_app.domain.catalog import Product
from checkout_app.domain.order import CartItem, Order, OrderPlaced
from checkout_app.domain.promotion import Promotion


class NotificationError(Exception):
    """Любой сбой отправки уведомления: сеть, таймаут, ответ не 2xx."""


class StoredDataError(Exception):
    """Строка хранилища нарушает инвариант домена: это битые данные, а не ошибка клиента."""

    def __init__(self, *, table: str, key: object, field: str, value: object) -> None:
        super().__init__(f"{table}[{key}].{field} = {value!r} violates a domain invariant")
        self.table, self.key, self.field, self.value = table, key, field, value


class ConcurrencyConflictError(ApplicationError):
    def __init__(self, *, order_id: uuid.UUID) -> None:
        super().__init__(str(order_id))
        self.order_id = order_id


class ProductRepository(Protocol):
    async def get_many(self, skus: Collection[str]) -> dict[str, Product]:
        """Неизвестных SKU в словаре нет: решение об ошибке принимает сценарий."""

    async def reserve(self, items: Sequence[CartItem]) -> None:
        """Списывает остатки всех позиций. Не хватает хотя бы одной - InsufficientStockError."""

    async def release(self, items: Sequence[CartItem]) -> None: ...


class PromotionRepository(Protocol):
    async def get(self, code: str) -> Promotion | None: ...

    async def is_redeemed_by(self, code: str, customer_id: uuid.UUID) -> bool: ...

    async def redeem(self, code: str, customer_id: uuid.UUID, order_id: uuid.UUID) -> None:
        """
        Увеличивает used_count и записывает использование покупателем.
        Лимит проверяется атомарно с записью: если used_count уже достиг max_uses - PromoExhaustedError.
        """

    async def release(self, code: str, customer_id: uuid.UUID) -> None: ...


class OrderRepository(Protocol):
    async def add(self, order: Order) -> None: ...

    async def get(self, order_id: uuid.UUID) -> Order | None:
        """Каждый вызов возвращает новый объект: изменения видны хранилищу только после save и commit."""

    async def save(self, order: Order) -> None:
        """Если заказ изменён с момента чтения - ConcurrencyConflictError"""


class UnitOfWork(Protocol):
    """Одна транзакция. Выход из async with без commit() откатывает все изменения."""

    @property
    def products(self) -> ProductRepository: ...

    @property
    def promotions(self) -> PromotionRepository: ...

    @property
    def orders(self) -> OrderRepository: ...

    async def __aenter__(self) -> Self: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None: ...

    async def commit(self) -> None: ...


class Notifier(Protocol):
    async def order_placed(self, event: OrderPlaced) -> None:
        """Любой сбой - NotificationError."""


class Clock(Protocol):
    def now(self) -> datetime.datetime: ...
