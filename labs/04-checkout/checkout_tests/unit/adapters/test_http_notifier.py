import asyncio
import json
import time
from collections.abc import Callable, Coroutine
from uuid import UUID

import httpx
import pytest

from checkout_app.adapters.notifier import HttpNotifier
from checkout_app.application.ports import NotificationError
from checkout_app.domain.money import Money
from checkout_app.domain.order import OrderPlaced

EVENT = OrderPlaced(order_id=UUID(int=1_000), email="buyer@example.com", total=Money(200_000))
NOTIFIER_TIMEOUT_S = 1.0

SyncTransportHandlerType = Callable[[httpx.Request], httpx.Response]
AsyncTransportHandlerType = Callable[[httpx.Request], Coroutine[None, None, httpx.Response]]

pytestmark = pytest.mark.asyncio


async def _send(
    handler: SyncTransportHandlerType | AsyncTransportHandlerType,
    *,
    notifier_timeout_s: float = NOTIFIER_TIMEOUT_S,
) -> None:
    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="http://notifier.test") as client:
        await HttpNotifier(client, timeout_s=notifier_timeout_s).order_placed(EVENT)


async def test_notifier_sends_legacy_request():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(202)

    await _send(handler)

    [request] = seen
    assert request.method == "POST"
    assert request.url.path == "/v1/notifications"
    assert json.loads(request.content) == {
        "template": "order_created",
        "email": "buyer@example.com",
        "order_id": "00000000-0000-0000-0000-0000000003e8",
        "total_kopecks": 200_000,
    }


async def test_notifier__not_ok_http_status():
    with pytest.raises(NotificationError) as err:
        await _send(lambda _: httpx.Response(503))

    assert isinstance(err.value.__cause__, httpx.HTTPStatusError)


async def test_notifier__connection_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("error", request=request)

    with pytest.raises(NotificationError) as err:
        await _send(handler)

    assert isinstance(err.value.__cause__, httpx.ConnectError)


async def test_notifier__overall_deadline():
    async def handler(_: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        return httpx.Response(202)

    started = time.perf_counter()
    with pytest.raises(NotificationError) as err:
        await _send(handler, notifier_timeout_s=0.05)

    assert isinstance(err.value.__cause__, TimeoutError)  # asyncio.timeout бросает встроенный TimeoutError, не httpx
    assert time.perf_counter() - started < 1
