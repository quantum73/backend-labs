"""
Часть 4: новое поведение. Каждое изменение — отдельный коммит, после рефакторинга, а не вместе с ним.
Вместе с этим файлом удаляется test_known_bugs.py.
"""

import asyncio
import json
import time
import uuid

import httpx
import pytest

from .helpers import FakeNotifier, Seed, assert_problem, checkout, checkout_body

pytestmark = pytest.mark.asyncio


# --- 4.1. Уведомление после коммита, без влияния на результат заказа ---


async def test_notification_is_sent_after_commit(client: httpx.AsyncClient, seed: Seed, notifier: FakeNotifier) -> None:
    sku = await seed.product()

    assert (await checkout(client, checkout_body([(sku, 1)]))).status_code == 201

    [call] = notifier.calls
    assert call["order_committed"] is True


async def test_notifier_failure_does_not_fail_checkout(
    client: httpx.AsyncClient, seed: Seed, notifier: FakeNotifier, capsys: pytest.CaptureFixture[str]
) -> None:
    sku = await seed.product(stock=5)
    notifier.mode = "fail"
    body = checkout_body([(sku, 1)])

    response = await checkout(client, body)

    assert response.status_code == 201, response.text
    assert await seed.orders_of(body["customer_id"]) == 1
    assert await seed.stock(sku) == 4
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    [failure] = [event for event in events if event.get("event") == "notification_failed"]
    assert failure["order_id"] == response.json()["id"]
    assert failure["level"] in {"warning", "error"}


async def test_hanging_notifier_does_not_hang_checkout(
    client: httpx.AsyncClient, seed: Seed, notifier: FakeNotifier
) -> None:
    sku = await seed.product()
    notifier.mode = "hang"  # отвечает через 30 с; notifier_timeout_s в тестах = 0.5

    started = time.perf_counter()
    response = await checkout(client, checkout_body([(sku, 1)]))
    elapsed = time.perf_counter() - started

    assert response.status_code == 201, response.text
    assert elapsed < 2.0, f"checkout took {elapsed:.2f}s"


# --- 4.2. Остатки не уходят в минус при параллельных покупках ---


async def test_concurrent_checkouts_do_not_oversell(client: httpx.AsyncClient, seed: Seed) -> None:
    sku = await seed.product(stock=3)

    responses = await asyncio.gather(*(checkout(client, checkout_body([(sku, 1)])) for _ in range(10)))

    statuses = sorted(response.status_code for response in responses)
    assert statuses == [201] * 3 + [409] * 7, statuses
    for response in responses:
        if response.status_code == 409:
            assert_problem(response, 409, "insufficient-stock")
    assert await seed.stock(sku) == 0


async def test_concurrent_checkouts_of_same_skus_in_different_order_do_not_deadlock(
    client: httpx.AsyncClient, seed: Seed
) -> None:
    sku_x = await seed.product(stock=100)
    sku_y = await seed.product(stock=100)
    bodies = [checkout_body([(sku_x, 1), (sku_y, 1)] if i % 2 else [(sku_y, 1), (sku_x, 1)]) for i in range(20)]

    responses = await asyncio.gather(*(checkout(client, body) for body in bodies))

    assert [response.status_code for response in responses] == [201] * 20, [r.text for r in responses]
    assert await seed.stock(sku_x) == 80
    assert await seed.stock(sku_y) == 80


# --- 4.3. Двойная отмена не возвращает остатки дважды ---


async def test_concurrent_cancels_restore_stock_once(client: httpx.AsyncClient, seed: Seed) -> None:
    sku = await seed.product(stock=10)
    code = await seed.promo(max_uses=5)
    order = (await checkout(client, checkout_body([(sku, 2)], promo_code=code))).json()

    responses = await asyncio.gather(*(client.post(f"/v1/orders/{order['id']}/cancel") for _ in range(5)))

    statuses = sorted(response.status_code for response in responses)
    assert statuses == [200] + [409] * 4, statuses
    assert await seed.stock(sku) == 10
    assert await seed.promo_used_count(code) == 0


async def test_cancel_unknown_order_is_still_404(client: httpx.AsyncClient) -> None:
    assert_problem(await client.post(f"/v1/orders/{uuid.uuid4()}/cancel"), 404, "order-not-found")
