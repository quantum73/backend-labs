import uuid

from loyalty_app.domain import Account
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
