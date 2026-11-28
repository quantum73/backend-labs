import uuid
from collections.abc import Callable

from checkout_app.application.errors import OrderNotFoundError
from checkout_app.application.ports import UnitOfWork
from checkout_app.domain.order import Order


class GetOrderHandler:
    def __init__(self, *, uow_factory: Callable[[], UnitOfWork]) -> None:
        self._uow_factory = uow_factory

    async def __call__(self, order_id: uuid.UUID) -> Order:
        async with self._uow_factory() as uow:
            order = await uow.orders.get(order_id)
            if order is None:
                raise OrderNotFoundError(order_id=order_id)

            return order
