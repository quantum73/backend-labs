"""Пять запросов API маркетплейса. На 10M заказов каждый из них медленный (часть 0 — замерь, части 1–2 — ускорь).

Контракт функций (сигнатуры и результаты) не меняется: на него опираются приёмочные тесты и бенчмарк.
Меняются SQL, индексы и устройство курсора в `admin_feed`.
"""

import base64
import binascii
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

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


Q4_ADMIN_FEED = text("""
    SELECT id, customer_id, seller_id, status, created_at, total_kopecks
    FROM orders
    ORDER BY created_at DESC, id DESC
    LIMIT :limit OFFSET :offset
""")


def _encode_cursor(payload: dict[str, object]) -> str:
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()


def _decode_cursor(cursor: str) -> dict[str, object]:
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor.encode()))
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InvalidCursorError(cursor) from exc
    if not isinstance(payload, dict):
        raise InvalidCursorError(cursor)
    return payload


async def admin_feed(conn: AsyncConnection, *, limit: int = 50, cursor: str | None = None) -> FeedPage:
    """Страница ленты. Курсор непрозрачный: клиент только передаёт обратно `next_cursor`."""
    offset = 0
    if cursor is not None:
        value = _decode_cursor(cursor).get("offset")
        if not isinstance(value, int) or value < 0:
            raise InvalidCursorError(cursor)
        offset = value
    rows = (await conn.execute(Q4_ADMIN_FEED, {"limit": limit + 1, "offset": offset})).all()
    items = [FeedOrder(*row) for row in rows[:limit]]
    next_cursor = _encode_cursor({"offset": offset + limit}) if len(rows) > limit else None
    return FeedPage(items, next_cursor)


async def admin_feed_cursors_at(conn: AsyncConnection, depths: Sequence[int]) -> list[str | None]:
    """Для бенчмарка: курсоры, с которых начинаются страницы на глубине `depths` (0 — первая страница, курсор None).

    Курсор на глубине d — тот, что вернула бы предыдущая страница: следующая страница начинается с d-й строки ленты.
    """
    del conn  # курсору-смещению БД не нужна
    return [_encode_cursor({"offset": depth}) if depth else None for depth in depths]


# --- Q5. Витрина региона: по 3 последних заказа каждого продавца региона ---


@dataclass(frozen=True, slots=True)
class SellerOrder:
    seller_id: int
    id: int
    created_at: datetime
    total_kopecks: int


Q5_REGION_LATEST = text("""
    SELECT seller_id, id, created_at, total_kopecks
    FROM (
        SELECT o.seller_id, o.id, o.created_at, o.total_kopecks,
               row_number() OVER (PARTITION BY o.seller_id ORDER BY o.created_at DESC, o.id DESC) AS rn
        FROM orders AS o
        JOIN sellers AS s ON s.id = o.seller_id
        WHERE s.region = :region
    ) AS ranked
    WHERE rn <= :per_seller
    ORDER BY seller_id, created_at DESC, id DESC
""")


async def region_latest_orders(conn: AsyncConnection, region: str, *, per_seller: int = 3) -> list[SellerOrder]:
    result = await conn.execute(Q5_REGION_LATEST, {"region": region, "per_seller": per_seller})
    return [SellerOrder(*row) for row in result]
