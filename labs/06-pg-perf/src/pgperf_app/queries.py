"""Пять запросов API маркетплейса. На 10M заказов каждый из них медленный (часть 0 — замерь, части 1–2 — ускорь).

Контракт функций (сигнатуры и результаты) не меняется: на него опираются приёмочные тесты и бенчмарк.
Меняются SQL, индексы и устройство курсора в `admin_feed`.
"""

import base64
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


class InvalidCursorError(ValueError):
    """Курсор не выдавался этим API или повреждён."""


# --- Q1. История заказов покупателя: последние N ---


@dataclass(frozen=True, slots=True)
class CustomerOrder:
    id: int
    seller_id: int
    status: str
    created_at: datetime
    total_kopecks: int


Q1_CUSTOMER_ORDERS = text("""
    SELECT id, seller_id, status, created_at, total_kopecks
    FROM orders
    WHERE customer_id = :customer_id
    ORDER BY created_at DESC, id DESC
    LIMIT :limit
""")


async def customer_orders(conn: AsyncConnection, customer_id: int, *, limit: int = 20) -> list[CustomerOrder]:
    result = await conn.execute(Q1_CUSTOMER_ORDERS, {"customer_id": customer_id, "limit": limit})
    return [CustomerOrder(*row) for row in result]


# --- Q2. Очередь продавца: оплаченные заказы, которые надо собрать, старые первыми ---


@dataclass(frozen=True, slots=True)
class PaidOrder:
    id: int
    customer_id: int
    created_at: datetime
    total_kopecks: int


Q2_SELLER_PAID_QUEUE = text("""
    SELECT id, customer_id, created_at, total_kopecks
    FROM orders
    WHERE seller_id = :seller_id AND status = 'paid'
    ORDER BY created_at, id
    LIMIT :limit
""")


async def seller_paid_queue(conn: AsyncConnection, seller_id: int, *, limit: int = 50) -> list[PaidOrder]:
    result = await conn.execute(Q2_SELLER_PAID_QUEUE, {"seller_id": seller_id, "limit": limit})
    return [PaidOrder(*row) for row in result]


# --- Q3. Выручка продавца за период [since, until) ---


@dataclass(frozen=True, slots=True)
class Revenue:
    orders: int
    revenue_kopecks: int


Q3_SELLER_REVENUE = text("""
    SELECT count(*), coalesce(sum(total_kopecks), 0)
    FROM orders
    WHERE seller_id = :seller_id AND created_at >= :since AND created_at < :until
""")


async def seller_revenue(conn: AsyncConnection, seller_id: int, *, since: datetime, until: datetime) -> Revenue:
    result = await conn.execute(Q3_SELLER_REVENUE, {"seller_id": seller_id, "since": since, "until": until})
    orders, revenue = result.one()
    return Revenue(orders, int(revenue))


# --- Q4. Лента всех заказов для поддержки: новые первыми, страница за страницей ---


@dataclass(frozen=True, slots=True)
class FeedOrder:
    id: int
    customer_id: int
    seller_id: int
    status: str
    created_at: datetime
    total_kopecks: int


@dataclass(frozen=True, slots=True)
class FeedPage:
    items: list[FeedOrder]
    next_cursor: str | None  # None — это последняя страница


Q4_FEED_FIRST = text("""
    SELECT id, customer_id, seller_id, status, created_at, total_kopecks
    FROM orders
    ORDER BY created_at DESC, id DESC
    LIMIT :limit
""")

# Отдельный запрос, а не `:created_at IS NULL OR …`: с OR условие не попало бы в Index Cond.
Q4_FEED_AFTER = text("""
    SELECT id, customer_id, seller_id, status, created_at, total_kopecks
    FROM orders
    WHERE (created_at, id) < (:created_at, :id)
    ORDER BY created_at DESC, id DESC
    LIMIT :limit
""")

Q4_FEED_POSITIONS = text("""
    SELECT position, created_at, id
    FROM (
        SELECT created_at, id, row_number() OVER (ORDER BY created_at DESC, id DESC) AS position
        FROM (SELECT created_at, id FROM orders ORDER BY created_at DESC, id DESC LIMIT :max_depth) AS head
    ) AS numbered
    WHERE position = ANY(:depths)
""")

_CURSOR_VERSION = 1
_BIGINT_MAX = 2**63 - 1


def _encode_cursor(created_at: datetime, order_id: int) -> str:
    """Курсор — позиция последней выданной строки. Меняется состав полей — увеличить `_CURSOR_VERSION`."""
    payload = {"v": _CURSOR_VERSION, "created_at": created_at.isoformat(), "id": order_id}
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()


def _decode_cursor(cursor: str) -> tuple[datetime, int]:
    """Позиция (created_at, id). Всё, что не выдавал `_encode_cursor`, — `InvalidCursorError`, а не ошибка драйвера."""
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor.encode()))
    except (ValueError, RecursionError) as exc:  # ValueError: не base64, не UTF-8, не JSON, слишком длинное число
        raise InvalidCursorError(cursor) from exc
    if not isinstance(payload, dict) or payload.get("v") != _CURSOR_VERSION:
        raise InvalidCursorError(cursor)

    created_at, order_id = payload.get("created_at"), payload.get("id")
    if not isinstance(created_at, str):
        raise InvalidCursorError(cursor)
    # bool — подкласс int; id больше bigint не принял бы драйвер
    if not isinstance(order_id, int) or isinstance(order_id, bool) or not 0 < order_id <= _BIGINT_MAX:
        raise InvalidCursorError(cursor)
    try:
        position = datetime.fromisoformat(created_at)
        if position.tzinfo is None:
            raise InvalidCursorError(cursor)
        return position.astimezone(UTC), order_id
    except (ValueError, OverflowError) as exc:  # OverflowError: дата у границы диапазона не переводится в UTC
        raise InvalidCursorError(cursor) from exc


async def admin_feed(conn: AsyncConnection, *, limit: int = 50, cursor: str | None = None) -> FeedPage:
    """Страница ленты. Курсор непрозрачный: клиент только передаёт обратно `next_cursor`."""
    if limit < 1:
        raise ValueError(f"limit must be at least 1, got {limit}")
    if cursor is None:
        result = await conn.execute(Q4_FEED_FIRST, {"limit": limit + 1})
    else:
        created_at, order_id = _decode_cursor(cursor)
        result = await conn.execute(Q4_FEED_AFTER, {"created_at": created_at, "id": order_id, "limit": limit + 1})
    rows = result.all()
    items = [FeedOrder(*row) for row in rows[:limit]]
    # Лишняя строка только показывает, что есть следующая страница. Курсор — от последней выданной.
    next_cursor = _encode_cursor(items[-1].created_at, items[-1].id) if len(rows) > limit else None
    return FeedPage(items, next_cursor)


async def admin_feed_cursors_at(conn: AsyncConnection, depths: Sequence[int]) -> list[str | None]:
    """Для бенчмарка: курсоры, с которых начинаются страницы на глубине `depths` (0 — первая страница, курсор None).

    Курсор на глубине d — позиция d-й строки ленты: его вернула бы страница, которая ею закончилась.
    Один запрос на все глубины: лента читается один раз до самой глубокой.
    """
    max_depth = max(depths, default=0)
    if max_depth == 0:
        return [None for _ in depths]
    result = await conn.execute(Q4_FEED_POSITIONS, {"max_depth": max_depth, "depths": sorted(set(depths))})
    cursors = {position: _encode_cursor(created_at, order_id) for position, created_at, order_id in result}
    return [cursors[depth] if depth else None for depth in depths]


# --- Q5. Витрина региона: по 3 последних заказа каждого продавца региона ---


@dataclass(frozen=True, slots=True)
class SellerOrder:
    seller_id: int
    id: int
    created_at: datetime
    total_kopecks: int


# Для каждого продавца региона — отдельный спуск по индексу (seller_id, created_at, id) INCLUDE (total_kopecks).
# Все колонки orders есть в индексе: новая колонка в SELECT вернёт обращения к таблице.
Q5_REGION_LATEST = text("""
    SELECT s.id AS seller_id, o.id, o.created_at, o.total_kopecks
    FROM sellers AS s
    CROSS JOIN LATERAL (
        SELECT id, created_at, total_kopecks
        FROM orders
        WHERE seller_id = s.id
        ORDER BY created_at DESC, id DESC
        LIMIT :per_seller
    ) AS o
    WHERE s.region = :region
    ORDER BY s.id, o.created_at DESC, o.id DESC
""")


async def region_latest_orders(conn: AsyncConnection, region: str, *, per_seller: int = 3) -> list[SellerOrder]:
    result = await conn.execute(Q5_REGION_LATEST, {"region": region, "per_seller": per_seller})
    return [SellerOrder(*row) for row in result]
