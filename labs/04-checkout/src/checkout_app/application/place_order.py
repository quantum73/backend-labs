import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import structlog

from checkout_app.application.ports import Clock, NotificationError, Notifier, UnitOfWork
from checkout_app.domain.errors import PromoNotFoundError, UnknownProductError
from checkout_app.domain.order import CartItem, Order, OrderLine, merge_cart
from checkout_app.domain.promotion import normalize_code

logger = structlog.get_logger()


@dataclass(frozen=True, slots=True)
class PlaceOrder:
    customer_id: uuid.UUID
    email: str
    items: Sequence[CartItem]
    promo_code: str | None


class PlaceOrderHandler:
    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        notifier: Notifier,
        clock: Clock,
        new_id: Callable[[], uuid.UUID],
    ) -> None:
        self._uow_factory = uow_factory
        self._notifier = notifier
        self._clock = clock
        self._new_id = new_id

    async def __call__(self, command: PlaceOrder) -> Order:
        """
        - Гарантия доставки: "at most once".
        Письмо не уйдёт, если сервис недоступен или процесс упал между commit и отправкой;
        - Когда понадобится outbox: когда письмо нельзя потерять (чек, юридически значимое уведомление).
        Тогда событие пишется в таблицу в той же транзакции, а отдельный процесс отправляет его с повторами.
        Гарантия станет "at least once", и получателю понадобится идемпотентность
        """
        items = merge_cart(command.items)
        now = self._clock.now()

        async with self._uow_factory() as uow:
            products = await uow.products.get_many([item.sku for item in items])
            missing = [item.sku for item in items if item.sku not in products]
            if missing:
                raise UnknownProductError(skus=missing)

            for item in items:
                products[item.sku].ensure_available(item.quantity)

            promotion = None
            promo_already_used = False
            if command.promo_code:
                code = normalize_code(command.promo_code)
                promotion = await uow.promotions.get(code)
                if promotion is None:
                    raise PromoNotFoundError(code=code)

                promo_already_used = await uow.promotions.is_redeemed_by(code, command.customer_id)

            lines = [
                OrderLine(
                    sku=item.sku,
                    unit_price=products[item.sku].price,
                    quantity=item.quantity,
                )
                for item in items
            ]
            order = Order.place(
                order_id=self._new_id(),
                customer_id=command.customer_id,
                email=command.email,
                lines=lines,
                promotion=promotion,
                promo_already_used=promo_already_used,
                now=now,
            )
            await uow.products.reserve(items)
            await uow.orders.add(order)
            if order.promo_code:
                await uow.promotions.redeem(order.promo_code, order.customer_id, order.id)

            await uow.commit()

        for event in order.pull_events():
            try:
                await self._notifier.order_placed(event)
            except NotificationError:
                logger.warning("notification_failed", order_id=str(event.order_id), exc_info=True)

        return order
