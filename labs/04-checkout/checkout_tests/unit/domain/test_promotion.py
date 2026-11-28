import dataclasses
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from checkout_app.domain.errors import (
    DomainError,
    PromoAlreadyUsedError,
    PromoExhaustedError,
    PromoExpiredError,
    PromoMinSubtotalError,
)
from checkout_app.domain.money import Money, Percent
from checkout_app.domain.promotion import Promotion, normalize_code

NOW = datetime(2026, 1, 1, tzinfo=UTC)
CODE = "SALE10"


def _promotion(**overrides: Any) -> Promotion:
    valid = Promotion(
        code=CODE,
        percent=Percent(10),
        min_subtotal=Money(100_000),
        max_discount=Money(50_000),
        valid_until=NOW + timedelta(days=1),
        max_uses=5,
        used_count=0,
    )
    return dataclasses.replace(valid, **overrides)


@pytest.mark.parametrize(
    ("raw_code", "expected_code"),
    [
        ("code123", "CODE123"),
        (" code123", "CODE123"),
        ("code123 ", "CODE123"),
        (" code123 ", "CODE123"),
        (" Code123 ", "CODE123"),
        (" CODE123", "CODE123"),
    ],
)
def test_normalize_code(raw_code: str, expected_code: str):
    assert normalize_code(raw_code) == expected_code


BROKEN_EVERYWHERE = {"valid_until": NOW, "min_subtotal": Money(1_000_000), "used_count": 5}
FIXED_EXPIRY = {"valid_until": NOW + timedelta(days=1)}
FIXED_MIN_SUBTOTAL = FIXED_EXPIRY | {"min_subtotal": Money(100_000)}
FIXED_ALL = FIXED_MIN_SUBTOTAL | {"used_count": 0}


@pytest.mark.parametrize(
    ("fixes", "already_used", "expected_error"),
    [
        pytest.param({}, True, PromoExpiredError, id="expired-first"),
        pytest.param(FIXED_EXPIRY, True, PromoMinSubtotalError, id="then-min-subtotal"),
        pytest.param(FIXED_MIN_SUBTOTAL, True, PromoAlreadyUsedError, id="then-already-used"),
        pytest.param(FIXED_MIN_SUBTOTAL, False, PromoExhaustedError, id="then-exhausted"),
    ],
)
def test_discount_for__rules_order(fixes: dict[str, Any], already_used: bool, expected_error: type[DomainError]):
    promotion = _promotion(**(BROKEN_EVERYWHERE | fixes))

    with pytest.raises(expected_error) as err:
        promotion.discount_for(Money(200_000), now=NOW, already_used_by_customer=already_used)

    assert err.value.code == CODE


def test_discount_for__all_rules_fixed():
    promotion = _promotion(**(BROKEN_EVERYWHERE | FIXED_ALL))
    assert promotion.discount_for(Money(200_000), now=NOW, already_used_by_customer=False) == Money(20_000)


@pytest.mark.parametrize(
    ("valid_until", "expired"),
    [
        pytest.param(NOW - timedelta(microseconds=1), True, id="before-now"),
        pytest.param(NOW, True, id="exactly-now"),
        pytest.param(NOW + timedelta(microseconds=1), False, id="after-now"),
    ],
)
def test_discount_for__expiry_boundary(valid_until: datetime, expired: bool):
    promotion = _promotion(valid_until=valid_until)
    if expired:
        with pytest.raises(PromoExpiredError):
            promotion.discount_for(Money(200_000), now=NOW, already_used_by_customer=False)
    else:
        assert promotion.discount_for(Money(200_000), now=NOW, already_used_by_customer=False) == Money(20_000)


def test_discount_for__min_subtotal_boundary():
    promotion = _promotion(min_subtotal=Money(100_000))
    assert promotion.discount_for(Money(100_000), now=NOW, already_used_by_customer=False) == Money(10_000)

    with pytest.raises(PromoMinSubtotalError) as err:
        promotion.discount_for(Money(99_999), now=NOW, already_used_by_customer=False)

    assert err.value.min_subtotal_kopecks == 100_000


def test_discount_for__last_use_is_allowed():
    promotion = _promotion(max_uses=5, used_count=4)
    assert promotion.discount_for(Money(200_000), now=NOW, already_used_by_customer=False) == Money(20_000)


@pytest.mark.parametrize(
    ("subtotal", "expected_discount"),
    [
        pytest.param(Money(499_999), Money(49_999), id="below-cap"),
        pytest.param(Money(500_000), Money(50_000), id="exactly-cap"),
        pytest.param(Money(1_000_000), Money(50_000), id="capped"),
    ],
)
def test_discount_for__max_discount_cap(subtotal: Money, expected_discount: Money):
    promotion = _promotion(percent=Percent(10), max_discount=Money(50_000))
    assert promotion.discount_for(subtotal, now=NOW, already_used_by_customer=False) == expected_discount
