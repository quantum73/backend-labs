import asyncio

import httpx
import pytest

from .helpers import Seed, assert_problem, checkout, checkout_body

pytestmark = pytest.mark.asyncio


async def test_concurrent_checkouts_do_not_exceed_promo_limit(
    client: httpx.AsyncClient,
    seed: Seed,
) -> None:
    sku = await seed.product(stock=100)
    code = await seed.promo(max_uses=3, used_count=2)

    responses = await asyncio.gather(
        *(checkout(client, checkout_body([(sku, 1)], promo_code=code)) for _ in range(10)),
    )
    statuses = sorted(response.status_code for response in responses)
    assert statuses == [201] + [409] * 9, statuses

    for response in responses:
        if response.status_code == 409:
            assert_problem(response, 409, "promo-exhausted")

    assert await seed.promo_used_count(code) == 3
    assert await seed.redemptions(code) == 1
    assert await seed.stock(sku) == 99
