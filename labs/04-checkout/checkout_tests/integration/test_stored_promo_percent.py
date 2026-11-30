import uuid

import httpx
import pytest

from checkout_tests.acceptance.helpers import FakeNotifier, Seed, checkout, checkout_body

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("percent_off", [0, 150])
async def test_promo_percent_outside_range_is_rejected_without_side_effects(
    client: httpx.AsyncClient,
    seed: Seed,
    notifier: FakeNotifier,
    percent_off: int,
) -> None:
    sku = await seed.product(price_kopecks=400_000, stock=5)
    code = await seed.promo(percent_off=percent_off)
    customer_id = str(uuid.uuid4())

    response = await checkout(client, checkout_body([(sku, 1)], customer_id=customer_id, promo_code=code))

    assert response.status_code == 500
    assert await seed.orders_of(customer_id) == 0
    assert await seed.stock(sku) == 5
    assert await seed.promo_used_count(code) == 0
    assert await seed.redemptions(code) == 0
    assert notifier.calls == []


@pytest.mark.parametrize(
    ("percent_off", "expected_discount"),
    [
        pytest.param(1, 4_000, id="lower-bound"),
        pytest.param(100, 400_000, id="upper-bound"),
    ],
)
async def test_promo_percent_bounds_are_accepted(
    client: httpx.AsyncClient, seed: Seed, percent_off: int, expected_discount: int
) -> None:
    sku = await seed.product(price_kopecks=400_000)
    code = await seed.promo(percent_off=percent_off)

    response = await checkout(client, checkout_body([(sku, 1)], promo_code=code))

    assert response.status_code == 201, response.text
    assert response.json()["discount_kopecks"] == expected_discount
