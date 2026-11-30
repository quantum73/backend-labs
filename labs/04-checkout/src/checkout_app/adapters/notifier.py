import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx

from checkout_app.application.ports import NotificationError, Notifier
from checkout_app.domain.order import OrderPlaced


@dataclass
class HttpNotifier:
    client: httpx.AsyncClient
    timeout_s: float

    async def order_placed(self, event: OrderPlaced) -> None:
        payload = {
            "template": "order_created",
            "email": event.email,
            "order_id": str(event.order_id),
            "total_kopecks": event.total.kopecks,
        }
        try:
            async with asyncio.timeout(self.timeout_s):
                response = await self.client.post("/v1/notifications", json=payload)
                response.raise_for_status()
        except (httpx.HTTPError, TimeoutError) as exc:
            raise NotificationError(f"order {event.order_id}: {exc!r}") from exc


if TYPE_CHECKING:

    def _conforms_to_port(client: httpx.AsyncClient, timeout_s: float) -> Notifier:
        return HttpNotifier(client, timeout_s)
