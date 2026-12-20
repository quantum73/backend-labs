import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from loyalty_tests.integration.helpers import rolled_back


@pytest_asyncio.fixture
async def conn(engine: AsyncEngine) -> AsyncIterator[AsyncConnection]:
    async with rolled_back(engine) as connection:
        yield connection


@pytest.fixture
def customer_id() -> uuid.UUID:
    """
    Изоляция тестов сервиса: свой покупатель на тест, с настоящими коммитами.
    Откат здесь не подходит:
    - сервис сам открывает и коммитит транзакции (engine.begin()), соединение с внешней транзакцией ему не передать;
    - тестам конкурентности нужны несколько соединений, которые видят коммиты друг друга и ждут блокировки строк;
    - с откатом проверялся бы не тот код, что работает в проде - без COMMIT и без ожидания FOR UPDATE.
    Строки остаются в БД, но тестам это не мешает, так как у каждого свой customer_id.
    """
    return uuid.uuid4()
