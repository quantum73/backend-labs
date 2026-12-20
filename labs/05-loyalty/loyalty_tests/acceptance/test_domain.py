"""
Приёмочные тесты домена (часть 1). Копируются ПОСЛЕ того, как домен написан через TDD по спецификации:
упавшие здесь тесты показывают, что твой TDD пропустил.
"""

import json
import uuid
from datetime import timedelta

import pytest

from loyalty_app.domain import (
    MAX_POINTS,
    MAX_TTL_DAYS,
    Account,
    Allocation,
    AlreadyRefundedError,
    DuplicateOperationError,
    InsufficientPointsError,
    InvalidPointsError,
    InvalidTtlError,
    OutOfOrderOperationError,
    UnknownOperationError,
)
from loyalty_tests.clocks import T0

DAY = timedelta(days=1)
US = timedelta(microseconds=1)


def new_account() -> Account:
    return Account.open(uuid.uuid4())


# --- начисление и сгорание ---


def test_accrued_points_are_on_balance() -> None:
    account = new_account()
    account.accrue(operation_id="a1", points=100, at=T0)
    account.accrue(operation_id="a2", points=50, at=T0)

    assert account.balance(at=T0) == 150


@pytest.mark.parametrize("points", [0, -1, MAX_POINTS + 1])
def test_accrue_rejects_points_out_of_range(points: int) -> None:
    with pytest.raises(InvalidPointsError):
        new_account().accrue(operation_id="a1", points=points, at=T0)


@pytest.mark.parametrize("points", [1, MAX_POINTS])
def test_accrue_accepts_points_bounds(points: int) -> None:
    account = new_account()
    account.accrue(operation_id="a1", points=points, at=T0)
    assert account.balance(at=T0) == points


@pytest.mark.parametrize("ttl_days", [0, -1, MAX_TTL_DAYS + 1])
def test_accrue_rejects_ttl_out_of_range(ttl_days: int) -> None:
    with pytest.raises(InvalidTtlError):
        new_account().accrue(operation_id="a1", points=10, at=T0, ttl_days=ttl_days)


def test_lot_expires_exactly_after_ttl() -> None:
    account = new_account()
    account.accrue(operation_id="a1", points=100, at=T0, ttl_days=30)

    assert account.balance(at=T0 + 30 * DAY - US) == 100
    assert account.balance(at=T0 + 30 * DAY) == 0


def test_default_ttl_is_365_days() -> None:
    account = new_account()
    account.accrue(operation_id="a1", points=100, at=T0)

    assert account.balance(at=T0 + 365 * DAY - US) == 100
    assert account.balance(at=T0 + 365 * DAY) == 0


# --- списание ---


def test_spend_takes_from_lot_that_expires_first() -> None:
    account = new_account()
    account.accrue(operation_id="long", points=100, at=T0, ttl_days=365)
    account.accrue(operation_id="promo", points=50, at=T0 + DAY, ttl_days=30)  # начислена позже, но сгорит раньше

    allocations = account.spend(operation_id="s1", points=70, at=T0 + 2 * DAY)

    assert allocations == [Allocation("promo", 50), Allocation("long", 20)]
    assert account.balance(at=T0 + 2 * DAY) == 80


def test_lots_expiring_at_the_same_moment_are_spent_in_accrual_order() -> None:
    account = new_account()
    account.accrue(operation_id="first", points=10, at=T0)
    account.accrue(operation_id="second", points=10, at=T0)

    assert account.spend(operation_id="s1", points=15, at=T0) == [Allocation("first", 10), Allocation("second", 5)]


def test_spend_skips_expired_and_empty_lots() -> None:
    account = new_account()
    account.accrue(operation_id="old", points=100, at=T0, ttl_days=1)
    account.accrue(operation_id="used", points=10, at=T0 + 2 * DAY)
    account.spend(operation_id="s1", points=10, at=T0 + 2 * DAY)
    account.accrue(operation_id="fresh", points=40, at=T0 + 3 * DAY)

    assert account.spend(operation_id="s2", points=40, at=T0 + 3 * DAY) == [Allocation("fresh", 40)]


def test_spend_whole_balance() -> None:
    account = new_account()
    account.accrue(operation_id="a1", points=100, at=T0)

    account.spend(operation_id="s1", points=100, at=T0)

    assert account.balance(at=T0) == 0


def test_insufficient_points_change_nothing() -> None:
    account = new_account()
    account.accrue(operation_id="a1", points=100, at=T0)
    account.accrue(operation_id="expired", points=500, at=T0, ttl_days=1)
    before = account.to_snapshot()

    with pytest.raises(InsufficientPointsError) as error:
        account.spend(operation_id="s1", points=101, at=T0 + 2 * DAY)

    assert (error.value.requested, error.value.available) == (101, 100)
    assert account.to_snapshot() == before
    # Неудачная операция не занимает operation_id
    assert account.spend(operation_id="s1", points=100, at=T0 + 2 * DAY) == [Allocation("a1", 100)]


@pytest.mark.parametrize("points", [0, -5, MAX_POINTS + 1])
def test_spend_rejects_points_out_of_range(points: int) -> None:
    account = new_account()
    account.accrue(operation_id="a1", points=100, at=T0)
    with pytest.raises(InvalidPointsError):
        account.spend(operation_id="s1", points=points, at=T0)


# --- возврат списания ---


def test_refund_returns_points_to_their_lots() -> None:
    account = new_account()
    account.accrue(operation_id="long", points=100, at=T0)
    account.accrue(operation_id="promo", points=50, at=T0, ttl_days=30)
    account.spend(operation_id="s1", points=70, at=T0 + DAY)

    assert account.refund(operation_id="r1", spend_operation_id="s1", at=T0 + 2 * DAY) == 70
    assert account.balance(at=T0 + 2 * DAY) == 150
    # Баллы вернулись в «промо» и снова сгорят через 30 дней от начисления
    assert account.balance(at=T0 + 30 * DAY) == 100


def test_refund_into_expired_lot_loses_those_points() -> None:
    account = new_account()
    account.accrue(operation_id="long", points=100, at=T0)
    account.accrue(operation_id="promo", points=50, at=T0, ttl_days=30)
    account.spend(operation_id="s1", points=70, at=T0 + DAY)  # promo 50 + long 20

    restored = account.refund(operation_id="r1", spend_operation_id="s1", at=T0 + 40 * DAY)

    assert restored == 20
    assert account.balance(at=T0 + 40 * DAY) == 100


def test_second_refund_of_same_spend_is_rejected() -> None:
    account = new_account()
    account.accrue(operation_id="a1", points=100, at=T0)
    account.spend(operation_id="s1", points=30, at=T0)
    account.refund(operation_id="r1", spend_operation_id="s1", at=T0)

    with pytest.raises(AlreadyRefundedError):
        account.refund(operation_id="r2", spend_operation_id="s1", at=T0)
    assert account.balance(at=T0) == 100


@pytest.mark.parametrize("spend_operation_id", ["nope", "a1"], ids=["unknown", "not-a-spend"])
def test_refund_requires_existing_spend(spend_operation_id: str) -> None:
    account = new_account()
    account.accrue(operation_id="a1", points=100, at=T0)

    with pytest.raises(UnknownOperationError):
        account.refund(operation_id="r1", spend_operation_id=spend_operation_id, at=T0)


# --- идемпотентность ---


def test_repeated_accrue_is_applied_once() -> None:
    account = new_account()
    account.accrue(operation_id="a1", points=100, at=T0)
    account.accrue(operation_id="a1", points=100, at=T0 + DAY)  # повтор позже — тот же результат

    assert account.balance(at=T0 + DAY) == 100


def test_repeated_spend_returns_original_allocations_even_if_balance_changed() -> None:
    account = new_account()
    account.accrue(operation_id="a1", points=100, at=T0)
    first = account.spend(operation_id="s1", points=60, at=T0)
    account.spend(operation_id="s2", points=40, at=T0)  # баланс теперь 0

    assert account.spend(operation_id="s1", points=60, at=T0 + DAY) == first
    assert account.balance(at=T0 + DAY) == 0


def test_repeated_refund_returns_original_result() -> None:
    account = new_account()
    account.accrue(operation_id="a1", points=100, at=T0)
    account.spend(operation_id="s1", points=30, at=T0)

    assert account.refund(operation_id="r1", spend_operation_id="s1", at=T0) == 30
    assert account.refund(operation_id="r1", spend_operation_id="s1", at=T0 + DAY) == 30
    assert account.balance(at=T0 + DAY) == 100


def test_replay_is_allowed_with_an_older_timestamp() -> None:
    account = new_account()
    account.accrue(operation_id="a1", points=100, at=T0)
    account.accrue(operation_id="a2", points=10, at=T0 + DAY)

    account.accrue(operation_id="a1", points=100, at=T0 - DAY)  # повтор не нарушает порядок времени

    assert account.balance(at=T0 + DAY) == 110


@pytest.mark.parametrize(
    "repeat",
    [
        pytest.param(lambda acc: acc.accrue(operation_id="op", points=101, at=T0), id="accrue-other-points"),
        pytest.param(lambda acc: acc.accrue(operation_id="op", points=100, at=T0, ttl_days=30), id="accrue-other-ttl"),
        pytest.param(lambda acc: acc.spend(operation_id="op", points=100, at=T0), id="other-kind"),
    ],
)
def test_same_operation_id_with_other_payload_is_rejected(repeat: object) -> None:
    account = new_account()
    account.accrue(operation_id="op", points=100, at=T0)

    with pytest.raises(DuplicateOperationError):
        repeat(account)  # type: ignore[operator]
    assert account.balance(at=T0) == 100


# --- порядок во времени и порядок проверок ---


def test_operation_older_than_last_one_is_rejected() -> None:
    account = new_account()
    account.accrue(operation_id="a1", points=100, at=T0 + DAY)

    with pytest.raises(OutOfOrderOperationError):
        account.accrue(operation_id="a2", points=10, at=T0)
    with pytest.raises(OutOfOrderOperationError):
        account.spend(operation_id="s1", points=10, at=T0)
    account.accrue(operation_id="a3", points=10, at=T0 + DAY)  # то же время — можно


def test_validation_comes_before_time_order() -> None:
    account = new_account()
    account.accrue(operation_id="a1", points=100, at=T0 + DAY)

    with pytest.raises(InvalidPointsError):
        account.spend(operation_id="s1", points=0, at=T0)


def test_time_order_comes_before_insufficient_points() -> None:
    account = new_account()
    account.accrue(operation_id="a1", points=100, at=T0 + DAY)

    with pytest.raises(OutOfOrderOperationError):
        account.spend(operation_id="s1", points=1_000, at=T0)


# --- снимок для хранения ---


def test_snapshot_is_json_and_restores_the_same_behavior() -> None:
    account = new_account()
    account.accrue(operation_id="long", points=100, at=T0)
    account.accrue(operation_id="promo", points=50, at=T0, ttl_days=30)
    account.spend(operation_id="s1", points=70, at=T0 + DAY)

    restored = Account.from_snapshot(json.loads(json.dumps(account.to_snapshot())))

    assert restored.customer_id == account.customer_id
    assert restored.balance(at=T0 + DAY) == 80
    assert restored.spend(operation_id="s1", points=70, at=T0 + 2 * DAY) == [
        Allocation("promo", 50),
        Allocation("long", 20),
    ]
    assert restored.refund(operation_id="r1", spend_operation_id="s1", at=T0 + 2 * DAY) == 70
    with pytest.raises(OutOfOrderOperationError):
        restored.accrue(operation_id="a9", points=1, at=T0)
