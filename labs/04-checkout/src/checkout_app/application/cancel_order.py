import uuid
from collections.abc import Callable
from dataclasses import dataclass

from checkout_app.application.errors import OrderNotFoundError
from checkout_app.application.ports import Clock, ConcurrencyConflictError, UnitOfWork
from checkout_app.domain.order import CartItem, Order


@dataclass(frozen=True, slots=True)
class CancelOrder:
    order_id: uuid.UUID


class CancelOrderHandler:
    def __init__(self, *, uow_factory: Callable[[], UnitOfWork], clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    async def _cancel_once(self, command: CancelOrder) -> Order:
        async with self._uow_factory() as uow:
            order = await uow.orders.get(command.order_id)
            if order is None:
                raise OrderNotFoundError(order_id=command.order_id)

            order.cancel(now=self._clock.now())
            await uow.orders.save(order)
            await uow.products.release([CartItem(line.sku, line.quantity) for line in order.lines])
            if order.promo_code:
                await uow.promotions.release(order.promo_code, order.customer_id)

            await uow.commit()

        return order

    async def __call__(self, command: CancelOrder) -> Order:
        try:
            return await self._cancel_once(command)
        except ConcurrencyConflictError:
            # Уже кто-то закоммитил -> перечитываем и домен сам скажет "уже отменён".
            return await self._cancel_once(command)
