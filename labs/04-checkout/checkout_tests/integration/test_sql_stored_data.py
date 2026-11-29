import json

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from checkout_app.adapters.sql.uow import SqlUnitOfWork
from checkout_app.application.ports import StoredDataError
from checkout_tests.acceptance.helpers import Seed, assert_problem, checkout, checkout_body

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("percent_off", [0, 150])
async def test_adapter_reports_broken_promo_row(seed: Seed, db: AsyncEngine, percent_off: int) -> None:
    code = await seed.promo(percent_off=percent_off)

    async with SqlUnitOfWork(db) as uow:
        with pytest.raises(StoredDataError) as err:
            await uow.promotions.get(code)

    assert (err.value.table, err.value.key, err.value.field, err.value.value) == (
        "promo_codes",
        code,
        "percent_off",
        percent_off,
    )
    assert isinstance(err.value.__cause__, ValueError)


async def test_broken_promo_row_is_logged_and_hidden_from_client(
    client: httpx.AsyncClient, seed: Seed, capsys: pytest.CaptureFixture[str]
) -> None:
    sku = await seed.product(price_kopecks=400_000)
    code = await seed.promo(percent_off=150)
    capsys.readouterr()

    response = await checkout(client, checkout_body([(sku, 1)], promo_code=code))

    problem = assert_problem(response, 500, "internal-error")
    assert "detail" not in problem

    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    [logged] = [event for event in events if event["event"] == "stored_data_error"]
    assert logged["level"] == "error"
    assert (logged["table"], logged["key"], logged["field"], logged["value"]) == (
        "promo_codes",
        code,
        "percent_off",
        150,
    )
