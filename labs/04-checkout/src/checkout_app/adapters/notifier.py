from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx

from checkout_app.application.ports import NotificationError, Notifier
from checkout_app.domain.order import OrderPlaced


@dataclass
class HttpNotifier:
    client: httpx.AsyncClient

    async def order_placed(self, event: OrderPlaced) -> None:
        payload = {
            "template": "order_created",
            "email": event.email,
            "order_id": str(event.order_id),
            "total_kopecks": event.total.kopecks,
        }
        try:
            response = await self.client.post("/v1/notifications", json=payload)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise NotificationError(f"order {event.order_id}: {exc!r}") from exc


if TYPE_CHECKING:

    def _conforms_to_port(client: httpx.AsyncClient) -> Notifier:
        return HttpNotifier(client)
