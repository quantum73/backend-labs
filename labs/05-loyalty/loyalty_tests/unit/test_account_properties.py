import itertools
import uuid
from datetime import timedelta

import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule

from loyalty_app.domain import Account, AlreadyRefundedError, InsufficientPointsError
from loyalty_tests.clocks import T0


class AccountMachine(RuleBasedStateMachine):
    """Последовательности начислений, списаний, возвратов и ожидания.

    Машина не повторяет формулы домена: она помнит только то, что видно снаружи
    (какие партии начислены, сколько списано, что возвращено), и проверяет связи между операциями.
    Точные границы сгорания и операции «из прошлого» проверяют пример-тесты в test_domain.py.
    """

    def __init__(self) -> None:
        super().__init__()
        self.account = Account.open(uuid.uuid4())
        self.now = T0
        self._ids = itertools.count(1)
        self.lot_ids: set[str] = set()
        self.spends: dict[str, int] = {}
        self.refunded: set[str] = set()

    def _next_id(self, prefix: str) -> str:
        return f"{prefix}{next(self._ids)}"

    @rule(points=st.integers(1, 1_000), ttl_days=st.integers(1, 365))
    def accrue(self, points: int, ttl_days: int) -> None:
        before = self.account.balance(at=self.now)
        op = self._next_id("a")

        self.account.accrue(operation_id=op, points=points, at=self.now, ttl_days=ttl_days)

        self.lot_ids.add(op)
        assert self.account.balance(at=self.now) == before + points

        snapshot = self.account.to_snapshot()
        self.account.accrue(operation_id=op, points=points, at=self.now, ttl_days=ttl_days)
        assert self.account.to_snapshot() == snapshot  # повтор ничего не меняет

    @rule(points=st.integers(1, 2_000))
    def spend(self, points: int) -> None:
        before = self.account.balance(at=self.now)
        op = self._next_id("s")

        try:
            allocations = self.account.spend(operation_id=op, points=points, at=self.now)
        except InsufficientPointsError:
            assert points > before
            return

        assert sum(a.points for a in allocations) == points
        assert all(a.points > 0 for a in allocations)

        lot_ids = [a.lot_id for a in allocations]
        assert len(set(lot_ids)) == len(lot_ids)
        assert set(lot_ids) <= self.lot_ids
        assert self.account.balance(at=self.now) == before - points

        snapshot = self.account.to_snapshot()
        assert self.account.spend(operation_id=op, points=points, at=self.now) == allocations
        assert self.account.to_snapshot() == snapshot  # повтор возвращает первый результат и ничего не меняет
        self.spends[op] = points

    @precondition(lambda self: self.spends)
    @rule(data=st.data())
    def refund(self, data: st.DataObject) -> None:
        spend_id = data.draw(st.sampled_from(sorted(self.spends)))
        before = self.account.balance(at=self.now)

        try:
            restored = self.account.refund(
                operation_id=self._next_id("r"),
                spend_operation_id=spend_id,
                at=self.now,
            )
        except AlreadyRefundedError:
            assert spend_id in self.refunded
            return

        assert spend_id not in self.refunded
        assert 0 <= restored <= self.spends[spend_id]
        assert self.account.balance(at=self.now) == before + restored
        self.refunded.add(spend_id)

    @rule(days=st.integers(0, 120))
    def wait(self, days: int) -> None:
        before = self.account.balance(at=self.now)

        self.now += timedelta(days=days)

        assert self.account.balance(at=self.now) <= before  # без операций баллы только сгорают

    @invariant()
    def balance_is_never_negative(self) -> None:
        assert self.account.balance(at=self.now) >= 0

    @invariant()
    def snapshot_restores_behaviour(self) -> None:
        snapshot = self.account.to_snapshot()
        restored = Account.from_snapshot(snapshot)

        assert restored.to_snapshot() == snapshot
        assert restored.balance(at=self.now) == self.account.balance(at=self.now)
        # Сравнения снимков мало: баг, одинаково теряющий поле при записи и чтении, его проходит.
        # Поэтому проверяем поведение восстановленного счёта.
        for spend_id in self.refunded:
            with pytest.raises(AlreadyRefundedError):
                restored.refund(operation_id=self._next_id("r"), spend_operation_id=spend_id, at=self.now)


AccountMachine.TestCase.settings = settings(max_examples=200, stateful_step_count=30, deadline=None)
TestAccountProperties = AccountMachine.TestCase
