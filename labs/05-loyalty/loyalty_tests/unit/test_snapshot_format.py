"""Формат хранения счёта (R11) зафиксирован эталонным снимком.

Снимок лежит в БД (JSONB) и переживает версии кода. Если тест упал - изменился формат хранения:
снимки в старом формате уже записаны, поэтому нужна миграция или чтение обоих форматов, а не правка GOLDEN.
"""

import json
from datetime import timedelta
from uuid import UUID

import pytest

from loyalty_app.domain import Account, Allocation, AlreadyRefundedError, OutOfOrderOperationError
from loyalty_tests.clocks import T0

CUSTOMER_ID = UUID(int=1)

# Посчитано руками по сценарию из test_snapshot_format_is_stable:
# - a1: 100 баллов, ttl 365 → сгорает 2027-01-15; a2: 50 баллов, ttl 30 с 2026-01-16 → сгорает 2026-02-15;
# - s1 (70) берёт сначала из a2, которая сгорает раньше: a2 50, a1 20;
# - r1 возвращает s1 целиком (70) - обе партии ещё живы;
# - s2 (10) снова из a2: остатки a1 100, a2 40.
GOLDEN = {
    "customer_id": "00000000-0000-0000-0000-000000000001",
    "lots": [
        {
            "lot_id": "a1",
            "remaining": 100,
            "accrued_at": "2026-01-15T12:00:00+00:00",
            "expires_at": "2027-01-15T12:00:00+00:00",
        },
        {
            "lot_id": "a2",
            "remaining": 40,
            "accrued_at": "2026-01-16T12:00:00+00:00",
            "expires_at": "2026-02-15T12:00:00+00:00",
        },
    ],
    "operations": [
        {"operation_id": "a1", "kind": "accrue", "args": [100, 365], "allocations": [], "restored": 0},
        {"operation_id": "a2", "kind": "accrue", "args": [50, 30], "allocations": [], "restored": 0},
        {"operation_id": "s1", "kind": "spend", "args": [70], "allocations": [["a2", 50], ["a1", 20]], "restored": 0},
        {"operation_id": "r1", "kind": "refund", "args": ["s1"], "allocations": [], "restored": 70},
        {"operation_id": "s2", "kind": "spend", "args": [10], "allocations": [["a2", 10]], "restored": 0},
    ],
    "refunded": ["s1"],
    "last_at": "2026-01-19T12:00:00+00:00",
}


def _day(n: int) -> timedelta:
    return timedelta(days=n)


def test_snapshot_format_is_stable() -> None:
    account = Account.open(CUSTOMER_ID)
    account.accrue(operation_id="a1", points=100, at=T0)
    account.accrue(operation_id="a2", points=50, at=T0 + _day(1), ttl_days=30)
    account.spend(operation_id="s1", points=70, at=T0 + _day(2))
    account.refund(operation_id="r1", spend_operation_id="s1", at=T0 + _day(3))
    account.spend(operation_id="s2", points=10, at=T0 + _day(4))

    assert account.to_snapshot() == GOLDEN


def test_golden_snapshot_survives_json() -> None:
    """JSONB хранит только JSON: никаких кортежей, datetime и множеств в снимке."""
    assert json.loads(json.dumps(GOLDEN)) == GOLDEN


def test_stored_snapshot_restores_behaviour() -> None:
    account = Account.from_snapshot(GOLDEN)

    assert account.customer_id == CUSTOMER_ID
    assert account.balance(at=T0 + _day(4)) == 140
    assert account.balance(at=T0 + _day(31)) == 100  # a2 сгорела 2026-02-15: expires_at прочитан
    # повторы возвращают записанный результат и ничего не меняют
    assert account.spend(operation_id="s2", points=10, at=T0 + _day(4)) == [Allocation("a2", 10)]
    assert account.refund(operation_id="r1", spend_operation_id="s1", at=T0 + _day(3)) == 70
    assert account.balance(at=T0 + _day(4)) == 140

    with pytest.raises(AlreadyRefundedError):
        account.refund(operation_id="r2", spend_operation_id="s1", at=T0 + _day(5))
    with pytest.raises(OutOfOrderOperationError):
        account.accrue(operation_id="a3", points=1, at=T0 + _day(3))
