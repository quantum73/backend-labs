"""
Бывший зоопарк нестабильных тестов (часть 3). Каждый тест когда-то падал через раз; теперь это обычные тесты.
Рецепты воспроизведения, причины и починки — в описании PR лабы 5.
"""

import asyncio
from dataclasses import replace
from datetime import date

import pytest

from loyalty_tests.flaky_zoo import zoo


def test_z1_days_until_expiry() -> None:
    assert (
        zoo.days_until_expiry(
            expires_on=date(2027, 1, 2),
            today=date(2026, 12, 30),
        )
        == 3
    )


def test_z2_promo_rate() -> None:
    settings = replace(zoo.Settings(), bonus_rate=5)

    assert zoo.bonus_rate(settings) == 5


def test_z2_default_rate() -> None:
    assert zoo.bonus_rate(zoo.Settings()) == 1


def test_z3_accrual_publishes_one_event() -> None:
    bus = zoo.InMemoryEventBus()

    zoo.accrue_and_notify(bus, "alice")

    assert len(bus.published) == 1


@pytest.mark.asyncio
async def test_z4_background_sync_finishes() -> None:
    sync = zoo.BackgroundSync()

    sync.start()
    await asyncio.wait_for(sync.wait(), timeout=1)  # таймаут — защита от зависания, а не синхронизация

    assert sync.synced


def test_z5_gold_badges() -> None:
    assert zoo.tier_badges(15_000) == ["member", "silver", "gold"]


@pytest.mark.parametrize(
    ("purchases", "points"),
    [
        ([], 0),
        ([9_999], 0),  # 99,99 ₽ — меньше полных 100 рублей
        ([10_000], 1),
        ([10_000, 19_999, 25_050], 4),  # 1 + 1 + 2: остаток каждой покупки отбрасывается
    ],
)
def test_z6_total_accrual(purchases: list[int], points: int) -> None:
    assert zoo.total_accrual(purchases) == points


@pytest.mark.parametrize("amount", [0, -10_000])
def test_z6_non_positive_purchase_is_rejected(amount: int) -> None:
    with pytest.raises(ValueError, match="positive"):
        zoo.total_accrual([10_000, amount])
