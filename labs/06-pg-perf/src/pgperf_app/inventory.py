"""Остатки на складах и промо-бюджеты (части 3–4).

Код написан «как обычно пишут»: прочитать → проверить в Python → записать. На одном запросе за раз он верен.
Под конкурентной нагрузкой — нет. Найти, доказать тестом и починить — задача частей 3 и 4.
"""

import asyncio
import random
from collections.abc import Awaitable, Callable

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

SERIALIZATION_FAILURE = "40001"
RESERVE_ATTEMPTS = 15  # на одной горячей строке и 50 одновременных резервах хватало 11
RETRY_BASE_DELAY = 0.01
RETRY_MAX_DELAY = 1.0


async def _pause_before_retry(attempt: int) -> None:
    """Экспоненциальная пауза со случайным разбросом. Вызывать вне транзакции; перед первой попыткой (0) не ждёт."""
    if attempt > 0:
        await asyncio.sleep(random.uniform(0, min(RETRY_MAX_DELAY, RETRY_BASE_DELAY * 2 ** (attempt - 1))))  # noqa: S311


def _require_positive(qty: int) -> None:
    """Отрицательное `qty` прошло бы проверку остатка: резерв добавил бы товар, `transfer` увёз бы его обратно."""
    if qty < 1:
        raise ValueError(f"qty must be at least 1, got {qty}")


class OutOfStockError(Exception):
    def __init__(self, stock_id: int, requested: int) -> None:
        super().__init__(f"stock {stock_id}: not enough to reserve {requested}")
        self.stock_id = stock_id
        self.requested = requested


class PromoBudgetExceededError(Exception):
    def __init__(self, seller_id: int, amount_kopecks: int) -> None:
        super().__init__(f"seller {seller_id}: promo budget does not cover {amount_kopecks}")
        self.seller_id = seller_id
        self.amount_kopecks = amount_kopecks


class ReserveConflictError(Exception):
    """Товар мог быть, но все попытки проиграли конкурентам. В отличие от OutOfStockError, запрос можно повторить."""

    def __init__(self, stock_id: int, requested: int, attempts: int) -> None:
        super().__init__(f"stock {stock_id}: unable to reserve {requested} after {attempts} attempts")
        self.stock_id = stock_id
        self.requested = requested


class StockNotFoundError(Exception):
    def __init__(self, stock_id: int) -> None:
        super().__init__(f"stock {stock_id}: not found")
        self.stock_id = stock_id


# --- Часть 3. Резерв остатка ---
# Любой UPDATE stock увеличивает version, даже если сам её не проверяет: иначе код с проверкой версии
# (reserve_optimistic, форма правки остатка) не заметит чужую запись и затрёт её.

type ReserveFn = Callable[[AsyncEngine, int, int], Awaitable[int]]


async def reserve_naive(engine: AsyncEngine, stock_id: int, qty: int) -> int:
    """Списать `qty` с остатка; вернуть новый остаток. Не хватает — OutOfStockError, остаток не меняется."""
    _require_positive(qty)
    async with engine.begin() as conn:
        quantity: int = (
            await conn.execute(text("SELECT quantity FROM stock WHERE id = :id"), {"id": stock_id})
        ).scalar_one()
        if quantity < qty:
            raise OutOfStockError(stock_id, qty)
        new_quantity = quantity - qty
        await conn.execute(
            text("UPDATE stock SET quantity = :quantity, version = version + 1 WHERE id = :id"),
            {"quantity": new_quantity, "id": stock_id},
        )
        return new_quantity


async def reserve_atomic(engine: AsyncEngine, stock_id: int, qty: int) -> int:
    """
    Проверка и списание одной командой.
    После ожидания блокировки UPDATE сверяет WHERE со свежей версией строки.
    Неизвестный `stock_id` - тоже OutOfStockError: по пустому ответу его не отличить от нехватки.
    """
    _require_positive(qty)
    async with engine.begin() as conn:
        new_quantity: int | None = (
            await conn.execute(
                text(
                    "UPDATE stock SET quantity = quantity - :qty, version = version + 1 "
                    "WHERE id = :id AND quantity >= :qty RETURNING quantity"
                ),
                {"qty": qty, "id": stock_id},
            )
        ).scalar_one_or_none()
        if new_quantity is None:
            raise OutOfStockError(stock_id, qty)

        return new_quantity


async def reserve_locked(engine: AsyncEngine, stock_id: int, qty: int) -> int:
    """Строка заблокирована с чтения до коммита - остальные ждут на SELECT и читают уже новый остаток."""
    _require_positive(qty)
    async with engine.begin() as conn:
        quantity: int = (
            await conn.execute(
                text("SELECT quantity FROM stock WHERE id = :id FOR NO KEY UPDATE"),
                {"id": stock_id},
            )
        ).scalar_one()
        if quantity < qty:
            raise OutOfStockError(stock_id, qty)

        new_quantity = quantity - qty
        await conn.execute(
            text("UPDATE stock SET quantity = :quantity, version = version + 1 WHERE id = :id"),
            {"quantity": new_quantity, "id": stock_id},
        )
        return new_quantity


async def reserve_optimistic(engine: AsyncEngine, stock_id: int, qty: int) -> int:
    """Чтение без блокировки, запись — только если версия не изменилась. Конфликт — ноль обновлённых строк."""
    _require_positive(qty)
    for attempt in range(RESERVE_ATTEMPTS):
        await _pause_before_retry(attempt)
        async with engine.begin() as conn:
            row = (
                await conn.execute(
                    text("SELECT quantity, version FROM stock WHERE id = :id"),
                    {"id": stock_id},
                )
            ).one()
            quantity: int = row.quantity
            if quantity < qty:
                raise OutOfStockError(stock_id, qty)

            new_quantity = quantity - qty
            updated = await conn.execute(
                text(
                    "UPDATE stock SET quantity = :quantity, version = version + 1 "
                    "WHERE id = :id AND version = :version RETURNING id"
                ),
                {"quantity": new_quantity, "id": stock_id, "version": row.version},
            )
            if updated.first() is not None:
                return new_quantity

    raise ReserveConflictError(stock_id, qty, RESERVE_ATTEMPTS)


async def reserve_repeatable_read(engine: AsyncEngine, stock_id: int, qty: int) -> int:
    """Логика naive, но запись поверх чужого изменения PostgreSQL отменяет с 40001. Повторяем вместе с чтением."""
    _require_positive(qty)
    for attempt in range(RESERVE_ATTEMPTS):
        await _pause_before_retry(attempt)
        try:
            async with engine.connect() as connection:
                conn = await connection.execution_options(isolation_level="REPEATABLE READ")
                async with conn.begin():
                    quantity: int = (
                        await conn.execute(
                            text("SELECT quantity FROM stock WHERE id = :id"),
                            {"id": stock_id},
                        )
                    ).scalar_one()
                    if quantity < qty:
                        raise OutOfStockError(stock_id, qty)

                    new_quantity = quantity - qty
                    await conn.execute(
                        text("UPDATE stock SET quantity = :quantity, version = version + 1 WHERE id = :id"),
                        {"quantity": new_quantity, "id": stock_id},
                    )
                    return new_quantity
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) != SERIALIZATION_FAILURE:
                raise

    raise ReserveConflictError(stock_id, qty, RESERVE_ATTEMPTS)


# Стратегии для `uv run pgperf contention --strategy <имя>`. Свои добавляй сюда же (часть 3).
RESERVE_STRATEGIES: dict[str, ReserveFn] = {
    "naive": reserve_naive,
    "atomic": reserve_atomic,
    "locked": reserve_locked,
    "optimistic": reserve_optimistic,
    "repeatable_read": reserve_repeatable_read,
}

# Резерв, которым пользуется приложение (и приёмочные тесты).
reserve: ReserveFn = reserve_atomic


# --- Часть 3. Промо-бюджет продавца ---


async def spend_promo(engine: AsyncEngine, seller_id: int, order_id: int, amount_kopecks: int) -> None:
    """
    Оплатить часть заказа из промо-бюджета продавца. Сумма всех трат не должна превысить бюджет.
    Блокировка строки promo_budgets ставит траты одного продавца в очередь.
    Сумму считаем после неё отдельным запросом, потому что на READ COMMITTED он видит траты,
    закоммиченные за время ожидания. Уровень задан явно: на REPEATABLE READ сумма была бы по старому снимку,
    и бюджет превышался бы без единой ошибки.
    """
    async with engine.connect() as connection:
        conn = await connection.execution_options(isolation_level="READ COMMITTED")
        async with conn.begin():
            budget = (
                await conn.execute(
                    text("SELECT budget_kopecks FROM promo_budgets WHERE seller_id = :seller_id FOR NO KEY UPDATE"),
                    {"seller_id": seller_id},
                )
            ).scalar_one()
            spent = (
                await conn.execute(
                    text("SELECT coalesce(sum(amount_kopecks), 0) FROM promo_spends WHERE seller_id = :seller_id"),
                    {"seller_id": seller_id},
                )
            ).scalar_one()
            if spent + amount_kopecks > budget:
                raise PromoBudgetExceededError(seller_id, amount_kopecks)
            await conn.execute(
                text(
                    "INSERT INTO promo_spends (seller_id, order_id, amount_kopecks) "
                    "VALUES (:seller_id, :order_id, :amount)"
                ),
                {"seller_id": seller_id, "order_id": order_id, "amount": amount_kopecks},
            )


# --- Часть 4. Перемещение остатка между складами ---


async def transfer(engine: AsyncEngine, from_stock_id: int, to_stock_id: int, qty: int) -> None:
    """
    Переместить `qty` единиц с одного склада на другой атомарно.
    Не хватает — OutOfStockError, нет одного из складов — StockNotFoundError; остатки не меняются.

    Сначала блокируем обе строки по возрастанию id: у встречных перемещений порядок один, поэтому нет deadlock.
    """
    _require_positive(qty)
    async with engine.begin() as conn:
        rows = await conn.execute(
            text("SELECT id FROM stock WHERE id IN (:from_id, :to_id) ORDER BY id FOR NO KEY UPDATE"),
            {"from_id": from_stock_id, "to_id": to_stock_id},
        )
        found = set(rows.scalars())
        for stock_id in (from_stock_id, to_stock_id):
            if stock_id not in found:
                raise StockNotFoundError(stock_id)

        taken = await conn.execute(
            text(
                "UPDATE stock SET quantity = quantity - :qty, version = version + 1 "
                "WHERE id = :id AND quantity >= :qty RETURNING id"
            ),
            {"qty": qty, "id": from_stock_id},
        )
        if taken.first() is None:
            raise OutOfStockError(from_stock_id, qty)

        await conn.execute(
            text("UPDATE stock SET quantity = quantity + :qty, version = version + 1 WHERE id = :id"),
            {"qty": qty, "id": to_stock_id},
        )
