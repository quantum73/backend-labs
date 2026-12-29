"""Пять запросов дают те же результаты, что и наивный SQL (оракул), на данных с совпадающими created_at."""

import base64
import json

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from pgperf_app import queries
from pgperf_tests.conftest import CUSTOMERS, SELLERS

pytestmark = pytest.mark.asyncio

REGIONS = ("msk", "spb", "kzn", "ekb", "nsk", "krd", "nnv", "smr")


async def _rows(conn: AsyncConnection, sql: str, **params: object) -> list[tuple[object, ...]]:
    return [tuple(row) for row in await conn.execute(text(sql), params)]


async def test_customer_orders_match_oracle(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        for customer_id in range(1, CUSTOMERS + 1, 7):
            for limit in (1, 20, 500):
                expected = await _rows(
                    conn,
                    "SELECT id, seller_id, status, created_at, total_kopecks FROM orders "
                    "WHERE customer_id = :c ORDER BY created_at DESC, id DESC LIMIT :l",
                    c=customer_id,
                    l=limit,
                )
                got = await queries.customer_orders(conn, customer_id, limit=limit)
                assert [(o.id, o.seller_id, o.status, o.created_at, o.total_kopecks) for o in got] == expected


async def test_customer_orders_of_unknown_customer_are_empty(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        assert await queries.customer_orders(conn, 10**9) == []


async def test_seller_paid_queue_matches_oracle(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        checked_nonempty = 0
        for seller_id in range(1, SELLERS + 1):
            for limit in (5, 50):
                expected = await _rows(
                    conn,
                    "SELECT id, customer_id, created_at, total_kopecks FROM orders "
                    "WHERE seller_id = :s AND status = 'paid' ORDER BY created_at, id LIMIT :l",
                    s=seller_id,
                    l=limit,
                )
                got = await queries.seller_paid_queue(conn, seller_id, limit=limit)
                assert [(o.id, o.customer_id, o.created_at, o.total_kopecks) for o in got] == expected
                checked_nonempty += bool(expected)
        assert checked_nonempty > SELLERS  # данные действительно содержат оплаченные заказы


async def test_seller_revenue_matches_oracle_on_half_open_periods(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        # Границы периода совпадают с created_at существующих заказов: проверка [since, until)
        boundaries = [
            row[0]
            for row in await conn.execute(text("SELECT created_at FROM orders WHERE id % 3001 = 0 ORDER BY created_at"))
        ]
        assert len(boundaries) >= 5
        periods = [*zip(boundaries, boundaries[2:], strict=False), (boundaries[0], boundaries[0])]
        for seller_id in (1, 2, 3, 7, SELLERS):
            for since, until in periods:
                expected = await _rows(
                    conn,
                    "SELECT count(*), coalesce(sum(total_kopecks), 0) FROM orders "
                    "WHERE seller_id = :s AND created_at >= :a AND created_at < :b",
                    s=seller_id,
                    a=since,
                    b=until,
                )
                got = await queries.seller_revenue(conn, seller_id, since=since, until=until)
                assert [(got.orders, got.revenue_kopecks)] == expected


async def _oracle_feed_ids(conn: AsyncConnection) -> list[int]:
    return [row[0] for row in await conn.execute(text("SELECT id FROM orders ORDER BY created_at DESC, id DESC"))]


@pytest.mark.parametrize("limit", [1, 40, 997])
async def test_admin_feed_pages_cover_whole_feed_in_order(engine: AsyncEngine, limit: int) -> None:
    async with engine.connect() as conn:
        expected = await _oracle_feed_ids(conn)
        if limit == 1:
            expected = expected[:300]  # постранично по одной строке — только начало, иначе тест долгий
        seen: list[int] = []
        cursor = None
        while True:
            page = await queries.admin_feed(conn, limit=limit, cursor=cursor)
            assert len(page.items) <= limit
            seen.extend(item.id for item in page.items)
            if page.next_cursor is None or len(seen) >= len(expected):
                break
            assert len(page.items) == limit
            cursor = page.next_cursor
        assert seen[: len(expected)] == expected


async def test_admin_feed_last_page_has_no_next_cursor(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        total = len(await _oracle_feed_ids(conn))
        page = await queries.admin_feed(conn, limit=total)
        assert len(page.items) == total
        assert page.next_cursor is None


async def test_admin_feed_items_carry_order_fields(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        expected = await _rows(
            conn,
            "SELECT id, customer_id, seller_id, status, created_at, total_kopecks FROM orders "
            "ORDER BY created_at DESC, id DESC LIMIT 60",
        )
        first = await queries.admin_feed(conn, limit=30)
        second = await queries.admin_feed(conn, limit=30, cursor=first.next_cursor)
        got = [(o.id, o.customer_id, o.seller_id, o.status, o.created_at, o.total_kopecks) for o in first.items]
        got += [(o.id, o.customer_id, o.seller_id, o.status, o.created_at, o.total_kopecks) for o in second.items]
        assert got == expected


async def test_admin_feed_does_not_repeat_rows_when_new_orders_arrive(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:  # одна транзакция, в конце откат: другие тесты новых заказов не увидят
        expected = (await _oracle_feed_ids(conn))[:100]
        first = await queries.admin_feed(conn, limit=50)
        await conn.execute(
            text(
                "INSERT INTO orders (customer_id, seller_id, status, created_at, total_kopecks, delivery_address) "
                "SELECT 1, 1, 'created', now() + make_interval(secs => i), 10000, 'addr' FROM generate_series(1, 10) i"
            )
        )
        second = await queries.admin_feed(conn, limit=50, cursor=first.next_cursor)
        await conn.rollback()
        assert [o.id for o in first.items + second.items] == expected


@pytest.mark.parametrize(
    "cursor",
    [
        "not-base64!",
        base64.urlsafe_b64encode(b"not json").decode(),
        base64.urlsafe_b64encode(json.dumps([1, 2]).encode()).decode(),
        base64.urlsafe_b64encode(json.dumps({"unexpected": True}).encode()).decode(),
    ],
)
async def test_admin_feed_rejects_foreign_cursor(engine: AsyncEngine, cursor: str) -> None:
    async with engine.connect() as conn:
        with pytest.raises(queries.InvalidCursorError):
            await queries.admin_feed(conn, cursor=cursor)


@pytest.mark.parametrize("limit", [0, -1])
async def test_admin_feed_rejects_limit_below_one(engine: AsyncEngine, limit: int) -> None:
    async with engine.connect() as conn:
        with pytest.raises(ValueError, match="limit must be at least 1"):
            await queries.admin_feed(conn, limit=limit)


async def test_feed_cursors_for_benchmark_start_pages_at_given_depth(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        expected = await _oracle_feed_ids(conn)
        depths = [0, 1, 50, 1234, len(expected) - 5]
        cursors = await queries.admin_feed_cursors_at(conn, depths)
        for depth, cursor in zip(depths, cursors, strict=True):
            page = await queries.admin_feed(conn, limit=10, cursor=cursor)
            assert [o.id for o in page.items] == expected[depth : depth + 10]


@pytest.mark.parametrize("per_seller", [1, 3])
async def test_region_latest_orders_match_oracle(engine: AsyncEngine, per_seller: int) -> None:
    async with engine.connect() as conn:
        for region in REGIONS:
            expected = await _rows(
                conn,
                """
                SELECT seller_id, id, created_at, total_kopecks FROM (
                    SELECT o.seller_id, o.id, o.created_at, o.total_kopecks,
                           row_number() OVER (PARTITION BY o.seller_id ORDER BY o.created_at DESC, o.id DESC) AS rn
                    FROM orders o JOIN sellers s ON s.id = o.seller_id WHERE s.region = :r
                ) t WHERE rn <= :n ORDER BY seller_id, created_at DESC, id DESC
                """,
                r=region,
                n=per_seller,
            )
            got = await queries.region_latest_orders(conn, region, per_seller=per_seller)
            assert [(o.seller_id, o.id, o.created_at, o.total_kopecks) for o in got] == expected
            assert expected


async def test_region_without_sellers_has_no_orders(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        assert await queries.region_latest_orders(conn, "nowhere") == []


async def test_test_data_has_created_at_ties(engine: AsyncEngine) -> None:
    """Защита самих тестов: без совпадающих created_at ошибку в курсоре ленты не поймать."""
    async with engine.connect() as conn:
        groups = (
            await conn.execute(
                text("SELECT count(*) FROM (SELECT created_at FROM orders GROUP BY 1 HAVING count(*) >= 40) AS t")
            )
        ).scalar_one()
    assert groups >= 3
