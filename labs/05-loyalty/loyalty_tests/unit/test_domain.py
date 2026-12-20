import json
import uuid
from datetime import datetime, timedelta, tzinfo

import pytest

from loyalty_app.domain import (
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


def test_new_account_has_zero_balance() -> None:
    account = Account.open(uuid.uuid4())

    assert account.balance(at=T0) == 0


def test_accrue_adds_points_to_balance() -> None:
    account = Account.open(uuid.uuid4())

    account.accrue(operation_id="a1", points=100, at=T0)

    assert account.balance(at=T0) == 100


def test_two_accruals_add_up() -> None:
    account = Account.open(uuid.uuid4())

    account.accrue(operation_id="a1", points=100, at=T0)
    account.accrue(operation_id="a2", points=50, at=T0)

    assert account.balance(at=T0) == 150


@pytest.mark.parametrize(
    ("at", "expected"),
    [
        pytest.param(T0 + timedelta(days=30) - timedelta(microseconds=1), 100, id="just-before-expiry"),
        pytest.param(T0 + timedelta(days=30), 0, id="at-expiry"),
    ],
)
def test_lot_expires_exactly_at_expires_at(at: datetime, expected: int) -> None:
    account = Account.open(uuid.uuid4())

    account.accrue(operation_id="a1", points=100, at=T0, ttl_days=30)

    assert account.balance(at=at) == expected


@pytest.mark.parametrize(
    ("at", "expected"),
    [
        pytest.param(T0 + timedelta(days=365) - timedelta(microseconds=1), 100, id="just-before-expiry"),
        pytest.param(T0 + timedelta(days=365), 0, id="at-expiry"),
    ],
)
def test_lot_lives_365_days_by_default(at: datetime, expected: int) -> None:
    account = Account.open(uuid.uuid4())

    account.accrue(operation_id="a1", points=100, at=T0)

    assert account.balance(at=at) == expected


def test_balance_excludes_expired_lot() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="promo", points=50, at=T0, ttl_days=30)
    account.accrue(operation_id="long", points=100, at=T0)

    assert account.balance(at=T0 + timedelta(days=30)) == 100


def test_balance_before_accrual_excludes_lot() -> None:
    account = Account.open(uuid.uuid4())

    account.accrue(operation_id="a1", points=100, at=T0)

    assert account.balance(at=T0 - timedelta(microseconds=1)) == 0


@pytest.mark.parametrize("points", [1, 100_000], ids=["min", "max"])
def test_accrue_accepts_points_within_range(points: int) -> None:
    account = Account.open(uuid.uuid4())

    account.accrue(operation_id="a1", points=points, at=T0)

    assert account.balance(at=T0) == points


@pytest.mark.parametrize("points", [0, -1, 100_001], ids=["zero", "negative", "over-max"])
def test_accrue_rejects_points_out_of_range(points: int) -> None:
    account = Account.open(uuid.uuid4())

    with pytest.raises(InvalidPointsError) as err:
        account.accrue(operation_id="a1", points=points, at=T0)

    assert err.value.points == points


@pytest.mark.parametrize("ttl_days", [1, 365], ids=["min", "max"])
def test_accrue_accepts_ttl_within_range(ttl_days: int) -> None:
    account = Account.open(uuid.uuid4())

    account.accrue(operation_id="a1", points=100, at=T0, ttl_days=ttl_days)

    assert account.balance(at=T0 + timedelta(days=ttl_days) - timedelta(microseconds=1)) == 100


@pytest.mark.parametrize("ttl_days", [0, -1, 366], ids=["zero", "negative", "over-max"])
def test_accrue_rejects_ttl_out_of_range(ttl_days: int) -> None:
    account = Account.open(uuid.uuid4())

    with pytest.raises(InvalidTtlError) as err:
        account.accrue(operation_id="a1", points=100, at=T0, ttl_days=ttl_days)

    assert err.value.ttl_days == ttl_days


@pytest.mark.parametrize(
    "kwargs", [{"points": 100_001}, {"points": 50, "ttl_days": 366}], ids=["invalid-points", "invalid-ttl"]
)
def test_invalid_accrual_leaves_balance_unchanged(kwargs: dict[str, int]) -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)

    with pytest.raises((InvalidPointsError, InvalidTtlError)):
        account.accrue(operation_id="a2", at=T0, **kwargs)

    assert account.balance(at=T0) == 100


def test_accrue_rejects_naive_datetime() -> None:
    account = Account.open(uuid.uuid4())

    with pytest.raises(ValueError, match="timezone-aware"):
        account.accrue(operation_id="a1", points=100, at=T0.replace(tzinfo=None))


def test_balance_rejects_naive_datetime() -> None:
    account = Account.open(uuid.uuid4())

    with pytest.raises(ValueError, match="timezone-aware"):
        account.balance(at=T0.replace(tzinfo=None))


class _NoOffset(tzinfo):
    """tzinfo есть, а смещения нет: по определению Python такой datetime - naive."""

    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return None


def test_tzinfo_without_offset_counts_as_naive() -> None:
    account = Account.open(uuid.uuid4())

    with pytest.raises(ValueError, match="timezone-aware"):
        account.accrue(operation_id="a1", points=100, at=T0.replace(tzinfo=_NoOffset()))


def test_spend_reduces_balance() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)

    account.spend(operation_id="s1", points=30, at=T0)

    assert account.balance(at=T0) == 70


def test_spend_from_single_lot_returns_its_allocation() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)

    allocations = account.spend(operation_id="s1", points=30, at=T0)

    assert allocations == [Allocation("a1", 30)]


def test_spend_crosses_lots_in_accrual_order() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="first", points=10, at=T0)
    account.accrue(operation_id="second", points=10, at=T0)

    allocations = account.spend(operation_id="s1", points=15, at=T0)

    assert allocations == [Allocation("first", 10), Allocation("second", 5)]


def test_spend_takes_from_lot_that_expires_first() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="long", points=100, at=T0)
    account.accrue(operation_id="promo", points=50, at=T0 + timedelta(days=1), ttl_days=30)

    allocations = account.spend(operation_id="s1", points=70, at=T0 + timedelta(days=2))

    assert allocations == [Allocation("promo", 50), Allocation("long", 20)]


def test_lots_with_equal_expiry_are_spent_in_accrual_order() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="z-first", points=10, at=T0, ttl_days=31)
    account.accrue(operation_id="a-second", points=10, at=T0 + timedelta(days=1), ttl_days=30)

    allocations = account.spend(operation_id="s1", points=15, at=T0 + timedelta(days=2))

    assert allocations == [Allocation("z-first", 10), Allocation("a-second", 5)]


def test_spend_skips_expired_lots() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="promo", points=50, at=T0, ttl_days=30)
    account.accrue(operation_id="long", points=100, at=T0)

    allocations = account.spend(operation_id="s1", points=70, at=T0 + timedelta(days=30))

    assert allocations == [Allocation("long", 70)]


def test_spend_skips_emptied_lots() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=10, at=T0)
    account.accrue(operation_id="a2", points=10, at=T0)
    account.spend(operation_id="s1", points=10, at=T0)

    allocations = account.spend(operation_id="s2", points=5, at=T0)

    assert allocations == [Allocation("a2", 5)]


def test_last_point_of_a_lot_is_spendable() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=10, at=T0)
    account.spend(operation_id="s1", points=9, at=T0)

    allocations = account.spend(operation_id="s2", points=1, at=T0)

    assert allocations == [Allocation("a1", 1)]
    assert account.balance(at=T0) == 0


def test_spend_more_than_balance_raises_insufficient() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)

    with pytest.raises(InsufficientPointsError) as err:
        account.spend(operation_id="s1", points=101, at=T0)

    assert (err.value.requested, err.value.available) == (101, 100)


def test_spend_from_empty_account_reports_zero_available() -> None:
    account = Account.open(uuid.uuid4())

    with pytest.raises(InsufficientPointsError) as err:
        account.spend(operation_id="s1", points=1, at=T0)

    assert err.value.available == 0


def test_expired_points_are_not_available() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0, ttl_days=30)

    with pytest.raises(InsufficientPointsError) as err:
        account.spend(operation_id="s1", points=50, at=T0 + timedelta(days=30))

    assert err.value.available == 0


def test_insufficient_spend_leaves_lots_untouched() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=60, at=T0)
    account.accrue(operation_id="a2", points=40, at=T0)

    with pytest.raises(InsufficientPointsError):
        account.spend(operation_id="s1", points=101, at=T0)

    assert account.balance(at=T0) == 100
    assert account.spend(operation_id="s2", points=100, at=T0) == [Allocation("a1", 60), Allocation("a2", 40)]


@pytest.mark.parametrize("points", [1, 100_000], ids=["min", "max"])
def test_spend_accepts_points_within_range(points: int) -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100_000, at=T0)

    assert account.spend(operation_id="s1", points=points, at=T0) == [Allocation("a1", points)]


@pytest.mark.parametrize("points", [0, -1, 100_001], ids=["zero", "negative", "over-max"])
def test_spend_rejects_points_out_of_range(points: int) -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100_000, at=T0)

    with pytest.raises(InvalidPointsError):
        account.spend(operation_id="s1", points=points, at=T0)


def test_spend_rejects_naive_datetime() -> None:
    account = Account.open(uuid.uuid4())

    with pytest.raises(ValueError, match="timezone-aware"):
        account.spend(operation_id="s1", points=1, at=T0.replace(tzinfo=None))


def test_operation_at_the_same_time_as_previous_is_allowed() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)

    account.accrue(operation_id="a2", points=100, at=T0)

    assert account.balance(at=T0) == 200


def test_accrue_before_last_operation_raises_out_of_order() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0 + timedelta(days=1))

    with pytest.raises(OutOfOrderOperationError) as err:
        account.accrue(operation_id="a2", points=100, at=T0)

    assert (err.value.at, err.value.last_at) == (T0, T0 + timedelta(days=1))

    assert account.balance(at=T0 + timedelta(days=1)) == 100


def test_spend_before_last_operation_raises_out_of_order() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0 + timedelta(days=1))

    with pytest.raises(OutOfOrderOperationError):
        account.spend(operation_id="s1", points=10, at=T0)

    assert account.balance(at=T0 + timedelta(days=1)) == 100


def test_spend_moves_last_operation_time() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)
    account.spend(operation_id="s1", points=10, at=T0 + timedelta(days=1))

    with pytest.raises(OutOfOrderOperationError):
        account.accrue(operation_id="a2", points=100, at=T0)


def test_failed_operation_does_not_move_last_operation_time() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)
    with pytest.raises(InsufficientPointsError):
        account.spend(operation_id="s1", points=500, at=T0 + timedelta(days=2))

    account.accrue(operation_id="a2", points=100, at=T0 + timedelta(days=1))

    assert account.balance(at=T0 + timedelta(days=1)) == 200


def test_balance_in_the_past_is_allowed() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)
    account.accrue(operation_id="a2", points=50, at=T0 + timedelta(days=1))

    assert account.balance(at=T0) == 100


def test_repeated_accrual_does_not_add_points_twice() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)

    account.accrue(operation_id="a1", points=100, at=T0)

    assert account.balance(at=T0) == 100


def test_repeated_spend_returns_first_allocation_even_after_balance_changed() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)
    first = account.spend(operation_id="s1", points=60, at=T0)
    account.spend(operation_id="s2", points=40, at=T0 + timedelta(days=1))

    repeated = account.spend(operation_id="s1", points=60, at=T0 + timedelta(days=2))

    assert repeated == first
    assert account.balance(at=T0 + timedelta(days=2)) == 0


def test_repeat_with_time_in_the_past_returns_first_result() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)
    first = account.spend(operation_id="s1", points=30, at=T0 + timedelta(days=1))
    account.accrue(operation_id="a2", points=50, at=T0 + timedelta(days=2))

    account.accrue(operation_id="a1", points=100, at=T0)

    assert account.spend(operation_id="s1", points=30, at=T0) == first
    assert account.balance(at=T0 + timedelta(days=2)) == 120


@pytest.mark.parametrize(
    "kwargs", [{"points": 101}, {"points": 100, "ttl_days": 30}], ids=["other-points", "other-ttl"]
)
def test_accrue_with_same_id_and_other_arguments_raises_duplicate(kwargs: dict[str, int]) -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)

    with pytest.raises(DuplicateOperationError) as err:
        account.accrue(operation_id="a1", at=T0, **kwargs)

    assert err.value.operation_id == "a1"
    assert account.balance(at=T0) == 100


def test_spend_with_id_of_accrual_raises_duplicate() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="op", points=100, at=T0)

    with pytest.raises(DuplicateOperationError):
        account.spend(operation_id="op", points=10, at=T0)

    assert account.balance(at=T0) == 100


def test_spend_with_same_id_and_other_points_raises_duplicate() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)
    account.spend(operation_id="s1", points=10, at=T0)

    with pytest.raises(DuplicateOperationError):
        account.spend(operation_id="s1", points=11, at=T0)

    assert account.balance(at=T0) == 90


def test_failed_spend_does_not_take_operation_id() -> None:
    account = Account.open(uuid.uuid4())
    with pytest.raises(InsufficientPointsError):
        account.spend(operation_id="s1", points=50, at=T0)
    account.accrue(operation_id="a1", points=100, at=T0)

    assert account.spend(operation_id="s1", points=50, at=T0) == [Allocation("a1", 50)]


def test_invalid_accrual_does_not_take_operation_id() -> None:
    account = Account.open(uuid.uuid4())
    with pytest.raises(InvalidPointsError):
        account.accrue(operation_id="a1", points=0, at=T0)

    account.accrue(operation_id="a1", points=100, at=T0)

    assert account.balance(at=T0) == 100


def test_accrue_repeat_with_explicit_default_ttl_is_a_repeat() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)

    account.accrue(operation_id="a1", points=100, at=T0, ttl_days=365)

    assert account.balance(at=T0) == 100


def test_refund_of_unknown_spend_raises_unknown_operation() -> None:
    account = Account.open(uuid.uuid4())

    with pytest.raises(UnknownOperationError) as err:
        account.refund(operation_id="r1", spend_operation_id="nope", at=T0)

    assert err.value.operation_id == "nope"  # называет списание, которое пытались вернуть, а не сам возврат


def test_refund_returns_spent_points_to_balance() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)
    account.spend(operation_id="s1", points=30, at=T0)

    restored = account.refund(operation_id="r1", spend_operation_id="s1", at=T0)

    assert restored == 30
    assert account.balance(at=T0) == 100


def test_refund_of_accrual_raises_unknown_operation() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)

    with pytest.raises(UnknownOperationError):
        account.refund(operation_id="r1", spend_operation_id="a1", at=T0)

    assert account.balance(at=T0) == 100


def test_refund_of_failed_spend_raises_unknown_operation() -> None:
    account = Account.open(uuid.uuid4())
    with pytest.raises(InsufficientPointsError):
        account.spend(operation_id="s1", points=10, at=T0)

    with pytest.raises(UnknownOperationError):
        account.refund(operation_id="r1", spend_operation_id="s1", at=T0)


def test_second_refund_of_same_spend_raises_already_refunded() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)
    account.spend(operation_id="s1", points=30, at=T0)
    account.refund(operation_id="r1", spend_operation_id="s1", at=T0)

    with pytest.raises(AlreadyRefundedError) as err:
        account.refund(operation_id="r2", spend_operation_id="s1", at=T0)

    assert err.value.spend_operation_id == "s1"
    assert account.balance(at=T0) == 100


def test_refund_after_lot_expired_restores_only_live_share() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="long", points=100, at=T0)
    account.accrue(operation_id="promo", points=50, at=T0 + timedelta(days=1), ttl_days=30)
    account.spend(operation_id="s1", points=70, at=T0 + timedelta(days=2))
    refund_at = T0 + timedelta(days=31)

    restored = account.refund(operation_id="r1", spend_operation_id="s1", at=refund_at)

    assert restored == 20
    assert account.balance(at=refund_at) == 100


def test_refund_at_lot_expiry_loses_its_share() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="promo", points=50, at=T0, ttl_days=30)
    account.spend(operation_id="s1", points=50, at=T0)

    restored = account.refund(operation_id="r1", spend_operation_id="s1", at=T0 + timedelta(days=30))

    assert restored == 0
    assert account.balance(at=T0 + timedelta(days=30)) == 0


def test_refunded_points_expire_with_their_lot() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="promo", points=50, at=T0, ttl_days=30)
    account.spend(operation_id="s1", points=50, at=T0 + timedelta(days=1))

    account.refund(operation_id="r1", spend_operation_id="s1", at=T0 + timedelta(days=2))

    assert account.balance(at=T0 + timedelta(days=30) - timedelta(microseconds=1)) == 50
    assert account.balance(at=T0 + timedelta(days=30)) == 0


def test_refunded_points_are_spent_again_in_expiry_order() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="long", points=100, at=T0)
    account.accrue(operation_id="promo", points=50, at=T0, ttl_days=30)
    account.spend(operation_id="s1", points=70, at=T0)
    account.refund(operation_id="r1", spend_operation_id="s1", at=T0)

    assert account.spend(operation_id="s2", points=60, at=T0) == [Allocation("promo", 50), Allocation("long", 10)]


def test_repeated_refund_returns_first_result_and_restores_once() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)
    account.spend(operation_id="s1", points=30, at=T0)
    account.refund(operation_id="r1", spend_operation_id="s1", at=T0)

    restored = account.refund(operation_id="r1", spend_operation_id="s1", at=T0 + timedelta(days=1))

    assert restored == 30
    assert account.balance(at=T0 + timedelta(days=1)) == 100


def test_refund_reusing_another_operation_id_raises_duplicate() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)
    account.spend(operation_id="s1", points=30, at=T0)
    account.spend(operation_id="s2", points=20, at=T0)
    account.refund(operation_id="r1", spend_operation_id="s1", at=T0)

    with pytest.raises(DuplicateOperationError):
        account.refund(operation_id="s2", spend_operation_id="s2", at=T0)
    with pytest.raises(DuplicateOperationError):
        account.refund(operation_id="r1", spend_operation_id="s2", at=T0)

    assert account.balance(at=T0) == 80


def test_refund_before_last_operation_raises_out_of_order() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)
    account.spend(operation_id="s1", points=30, at=T0 + timedelta(days=2))

    with pytest.raises(OutOfOrderOperationError):
        account.refund(operation_id="r1", spend_operation_id="s1", at=T0 + timedelta(days=1))

    assert account.balance(at=T0 + timedelta(days=2)) == 70


def test_refund_moves_last_operation_time() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)
    account.spend(operation_id="s1", points=30, at=T0)
    account.refund(operation_id="r1", spend_operation_id="s1", at=T0 + timedelta(days=1))

    with pytest.raises(OutOfOrderOperationError):
        account.accrue(operation_id="a2", points=100, at=T0)


def test_refund_rejects_naive_datetime() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)
    account.spend(operation_id="s1", points=30, at=T0)

    with pytest.raises(ValueError, match="timezone-aware"):
        account.refund(operation_id="r1", spend_operation_id="s1", at=T0.replace(tzinfo=None))


def test_duplicate_wins_over_invalid_points() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)

    with pytest.raises(DuplicateOperationError):
        account.accrue(operation_id="a1", points=0, at=T0)


def test_duplicate_wins_over_out_of_order() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0 + timedelta(days=1))

    with pytest.raises(DuplicateOperationError):
        account.accrue(operation_id="a1", points=101, at=T0)


def test_duplicate_wins_over_naive_datetime() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)

    with pytest.raises(DuplicateOperationError):
        account.accrue(operation_id="a1", points=101, at=T0.replace(tzinfo=None))


def test_invalid_points_win_over_out_of_order() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0 + timedelta(days=1))

    with pytest.raises(InvalidPointsError):
        account.spend(operation_id="s1", points=0, at=T0)


def test_invalid_ttl_wins_over_out_of_order() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0 + timedelta(days=1))

    with pytest.raises(InvalidTtlError):
        account.accrue(operation_id="a2", points=100, at=T0, ttl_days=0)


def test_out_of_order_wins_over_insufficient_points() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0 + timedelta(days=1))

    with pytest.raises(OutOfOrderOperationError):
        account.spend(operation_id="s1", points=500, at=T0)


def test_out_of_order_wins_over_unknown_spend() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0 + timedelta(days=1))

    with pytest.raises(OutOfOrderOperationError):
        account.refund(operation_id="r1", spend_operation_id="nope", at=T0)


def test_out_of_order_wins_over_already_refunded() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)
    account.spend(operation_id="s1", points=30, at=T0)
    account.refund(operation_id="r1", spend_operation_id="s1", at=T0 + timedelta(days=1))

    with pytest.raises(OutOfOrderOperationError):
        account.refund(operation_id="r2", spend_operation_id="s1", at=T0)


def _roundtrip(account: Account) -> Account:
    return Account.from_snapshot(json.loads(json.dumps(account.to_snapshot())))


def test_snapshot_of_new_account_roundtrips_through_json() -> None:
    account = Account.open(uuid.uuid4())

    restored = _roundtrip(account)

    assert restored.customer_id == account.customer_id
    assert restored.balance(at=T0) == 0


def test_snapshot_restores_lots() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="long", points=100, at=T0)
    account.accrue(operation_id="promo", points=50, at=T0, ttl_days=30)
    account.spend(operation_id="s1", points=20, at=T0)

    restored = _roundtrip(account)

    for at in (T0, T0 + timedelta(days=30), T0 - timedelta(microseconds=1)):
        assert restored.balance(at=at) == account.balance(at=at)
    assert restored.spend(operation_id="s2", points=40, at=T0) == [Allocation("promo", 30), Allocation("long", 10)]


def test_snapshot_restores_operation_history() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)
    first = account.spend(operation_id="s1", points=30, at=T0)

    restored = _roundtrip(account)

    assert restored.spend(operation_id="s1", points=30, at=T0 + timedelta(days=1)) == first
    assert restored.balance(at=T0 + timedelta(days=1)) == 70
    with pytest.raises(DuplicateOperationError):
        restored.accrue(operation_id="a1", points=101, at=T0 + timedelta(days=1))


def test_snapshot_restores_refunds() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)
    account.spend(operation_id="s1", points=30, at=T0)
    account.refund(operation_id="r1", spend_operation_id="s1", at=T0)

    restored = _roundtrip(account)

    assert restored.refund(operation_id="r1", spend_operation_id="s1", at=T0) == 30
    with pytest.raises(AlreadyRefundedError):
        restored.refund(operation_id="r2", spend_operation_id="s1", at=T0)
    assert restored.balance(at=T0) == 100


def test_snapshot_restores_last_operation_time() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0 + timedelta(days=1))

    restored = _roundtrip(account)

    with pytest.raises(OutOfOrderOperationError):
        restored.accrue(operation_id="a2", points=100, at=T0)


def test_snapshot_keeps_accrual_order_of_lots_with_equal_expiry() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="z-first", points=10, at=T0, ttl_days=31)
    account.accrue(operation_id="a-second", points=10, at=T0 + timedelta(days=1), ttl_days=30)

    restored = _roundtrip(account)

    allocations = restored.spend(operation_id="s1", points=15, at=T0 + timedelta(days=2))
    assert allocations == [Allocation("z-first", 10), Allocation("a-second", 5)]


def test_snapshot_of_restored_account_equals_original() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)
    account.accrue(operation_id="promo", points=50, at=T0, ttl_days=30)
    account.spend(operation_id="s1", points=70, at=T0 + timedelta(days=1))
    account.refund(operation_id="r1", spend_operation_id="s1", at=T0 + timedelta(days=31))
    snapshot = account.to_snapshot()

    assert _roundtrip(account).to_snapshot() == snapshot


def test_snapshot_names_lot_balance_remaining() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="a1", points=100, at=T0)
    account.spend(operation_id="s1", points=30, at=T0)

    [lot] = account.to_snapshot()["lots"]

    assert lot["remaining"] == 70
    assert "points" not in lot


def test_account_is_equal_by_customer_not_by_state() -> None:
    customer_id = uuid.uuid4()
    account = Account.open(customer_id)
    account.accrue(operation_id="a1", points=100, at=T0)
    same_customer = Account.open(customer_id)

    assert account == same_customer
    assert hash(account) == hash(same_customer)
    assert account != Account.open(uuid.uuid4())


def test_account_repr_hides_operation_history() -> None:
    account = Account.open(uuid.uuid4())
    account.accrue(operation_id="secret-op", points=100, at=T0)

    assert "secret-op" not in repr(account)
    assert str(account.customer_id) in repr(account)


def test_account_internal_state_is_not_a_constructor_argument() -> None:
    with pytest.raises(TypeError):
        Account(customer_id=uuid.uuid4(), _lots=[])  # type: ignore[call-arg]
