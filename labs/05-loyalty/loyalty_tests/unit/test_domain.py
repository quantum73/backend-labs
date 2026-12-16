import uuid

from loyalty_app.domain import Account
from loyalty_tests.clocks import T0


def test_new_account_has_zero_balance() -> None:
    account = Account.open(uuid.uuid4())

    assert account.balance(at=T0) == 0
