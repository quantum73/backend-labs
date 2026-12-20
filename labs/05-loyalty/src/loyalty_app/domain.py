from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Self
from uuid import UUID

MAX_POINTS = 100_000
MAX_TTL_DAYS = 365


class DomainError(Exception):
    """Нарушение правила счёта баллов."""


class InvalidPointsError(DomainError):
    def __init__(self, points: int) -> None:
        super().__init__(f"points must be within 1..{MAX_POINTS}, got {points}")
        self.points = points


class InvalidTtlError(DomainError):
    def __init__(self, ttl_days: int) -> None:
        super().__init__(f"ttl_days must be within 1..{MAX_TTL_DAYS}, got {ttl_days}")
        self.ttl_days = ttl_days


class InsufficientPointsError(DomainError):
    def __init__(self, *, requested: int, available: int) -> None:
        super().__init__(f"requested {requested} points, available {available}")
        self.requested = requested
        self.available = available


class DuplicateOperationError(DomainError):
    def __init__(self, operation_id: str) -> None:
        super().__init__(f"operation {operation_id!r} was already applied with other arguments")
        self.operation_id = operation_id


class UnknownOperationError(DomainError):
    def __init__(self, spend_operation_id: str) -> None:
        super().__init__(f"operation {spend_operation_id!r} is not an applied spend")
        self.spend_operation_id = spend_operation_id


class AlreadyRefundedError(DomainError):
    def __init__(self, spend_operation_id: str) -> None:
        super().__init__(f"spend {spend_operation_id!r} is already refunded")
        self.spend_operation_id = spend_operation_id


class OutOfOrderOperationError(DomainError):
    def __init__(self, *, at: datetime, last_at: datetime) -> None:
        super().__init__(f"operation at {at.isoformat()} is earlier than the last one at {last_at.isoformat()}")
        self.at = at
        self.last_at = last_at


def _require_aware(at: datetime) -> None:
    """naive datetime - ошибка вызывающего кода, а не правило домена: не приводим к UTC молча."""
    if at.utcoffset() is None:  # None и без tzinfo, и у tzinfo без смещения
        raise ValueError(f"`at` must be timezone-aware, got {at.isoformat()}")


def _check_points(points: int) -> None:
    if not 1 <= points <= MAX_POINTS:
        raise InvalidPointsError(points)


@dataclass(frozen=True, slots=True)
class Allocation:
    lot_id: str
    points: int


@dataclass
class Lot:
    lot_id: str
    remaining: int
    accrued_at: datetime
    expires_at: datetime

    def is_active(self, at: datetime) -> bool:
        return self.accrued_at <= at < self.expires_at


def _lot_to_json(lot: Lot) -> dict[str, Any]:
    return {
        "lot_id": lot.lot_id,
        "remaining": lot.remaining,
        "accrued_at": lot.accrued_at.isoformat(),
        "expires_at": lot.expires_at.isoformat(),
    }


def _lot_from_json(data: dict[str, Any]) -> Lot:
    return Lot(
        lot_id=data["lot_id"],
        remaining=data["remaining"],
        accrued_at=datetime.fromisoformat(data["accrued_at"]),
        expires_at=datetime.fromisoformat(data["expires_at"]),
    )


@dataclass(frozen=True, slots=True)
class _Operation:
    kind: str
    args: tuple[int | str, ...]
    allocations: tuple[Allocation, ...] = ()
    restored: int = 0


def _operation_to_json(operation_id: str, operation: _Operation) -> dict[str, Any]:
    return {
        "operation_id": operation_id,
        "kind": operation.kind,
        "args": list(operation.args),
        "allocations": [[allocation.lot_id, allocation.points] for allocation in operation.allocations],
        "restored": operation.restored,
    }


def _operation_from_json(data: dict[str, Any]) -> _Operation:
    return _Operation(
        kind=data["kind"],
        args=tuple(data["args"]),
        allocations=tuple(Allocation(lot_id, points) for lot_id, points in data["allocations"]),
        restored=data["restored"],
    )


@dataclass(eq=False)
class Account:
    """Сущность: равенство по customer_id, а не по состоянию.

    Создаётся только через open или from_snapshot: внутреннее состояние не попадает в конструктор
    и в repr, чтобы история операций не утекла в лог вместе с объектом.
    """

    customer_id: UUID
    _lots: list[Lot] = field(default_factory=list, init=False, repr=False)
    _last_at: datetime | None = field(default=None, init=False, repr=False)
    _operations: dict[str, _Operation] = field(default_factory=dict, init=False, repr=False)
    _refunded: set[str] = field(default_factory=set, init=False, repr=False)

    @classmethod
    def open(cls, customer_id: UUID) -> Self:
        return cls(customer_id=customer_id)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Account) and other.customer_id == self.customer_id

    def __hash__(self) -> int:
        return hash(self.customer_id)

    def accrue(
        self,
        *,
        operation_id: str,
        points: int,
        at: datetime,
        ttl_days: int = MAX_TTL_DAYS,
    ) -> None:
        if self._replay(operation_id, "accrue", (points, ttl_days)) is not None:
            return
        _check_points(points)
        if not 1 <= ttl_days <= MAX_TTL_DAYS:
            raise InvalidTtlError(ttl_days)
        _require_aware(at)
        self._check_order(at)
        self._lots.append(
            Lot(lot_id=operation_id, remaining=points, accrued_at=at, expires_at=at + timedelta(days=ttl_days))
        )
        self._operations[operation_id] = _Operation("accrue", (points, ttl_days))
        self._last_at = at

    def spend(
        self,
        *,
        operation_id: str,
        points: int,
        at: datetime,
    ) -> list[Allocation]:
        if (operation := self._replay(operation_id, "spend", (points,))) is not None:
            return list(operation.allocations)
        _check_points(points)
        _require_aware(at)
        self._check_order(at)
        available = self.balance(at=at)
        if points > available:
            raise InsufficientPointsError(requested=points, available=available)

        allocations: list[Allocation] = []
        left = points
        for lot in self._spendable_lots(at):
            if left == 0:
                break
            take = min(lot.remaining, left)
            lot.remaining -= take
            left -= take
            allocations.append(Allocation(lot.lot_id, take))
        self._operations[operation_id] = _Operation("spend", (points,), tuple(allocations))
        self._last_at = at
        return allocations

    def refund(
        self,
        *,
        operation_id: str,
        spend_operation_id: str,
        at: datetime,
    ) -> int:
        if (operation := self._replay(operation_id, "refund", (spend_operation_id,))) is not None:
            return operation.restored
        _require_aware(at)
        self._check_order(at)
        spend = self._operations.get(spend_operation_id)
        if spend is None or spend.kind != "spend":
            raise UnknownOperationError(spend_operation_id)
        if spend_operation_id in self._refunded:
            raise AlreadyRefundedError(spend_operation_id)

        restored = 0
        for allocation in spend.allocations:
            lot = self._lot(allocation.lot_id)
            if lot.is_active(at):
                lot.remaining += allocation.points
                restored += allocation.points
        self._refunded.add(spend_operation_id)
        self._operations[operation_id] = _Operation("refund", (spend_operation_id,), restored=restored)
        self._last_at = at
        return restored

    def _lot(self, lot_id: str) -> Lot:
        return next(lot for lot in self._lots if lot.lot_id == lot_id)

    def _replay(self, operation_id: str, kind: str, args: tuple[int | str, ...]) -> _Operation | None:
        """R7/R8: тот же id с теми же аргументами - повтор, с другими или другого вида - дубликат."""
        operation = self._operations.get(operation_id)
        if operation is None:
            return None
        if (operation.kind, operation.args) != (kind, args):
            raise DuplicateOperationError(operation_id)
        return operation

    def _check_order(self, at: datetime) -> None:
        """R9: история только растёт во времени, то же время - можно."""
        if self._last_at is not None and at < self._last_at:
            raise OutOfOrderOperationError(at=at, last_at=self._last_at)

    def _spendable_lots(self, at: datetime) -> list[Lot]:
        """R4: по возрастанию expires_at, при равенстве - в порядке начисления (sorted устойчив)."""
        live = (lot for lot in self._lots if lot.remaining > 0 and lot.is_active(at))
        return sorted(live, key=lambda lot: lot.expires_at)

    def balance(self, *, at: datetime) -> int:
        _require_aware(at)
        return sum(lot.remaining for lot in self._lots if lot.is_active(at))

    def to_snapshot(self) -> dict[str, Any]:
        """R11: JSON-совместимый снимок; from_snapshot восстанавливает поведение, а не только баланс."""
        return {
            "customer_id": str(self.customer_id),
            "lots": [_lot_to_json(lot) for lot in self._lots],
            "operations": [_operation_to_json(op_id, operation) for op_id, operation in self._operations.items()],
            "refunded": sorted(self._refunded),
            "last_at": self._last_at.isoformat() if self._last_at is not None else None,
        }

    @classmethod
    def from_snapshot(cls, snapshot: dict[str, Any]) -> Self:
        account = cls(customer_id=UUID(snapshot["customer_id"]))
        account._lots = [_lot_from_json(item) for item in snapshot["lots"]]
        account._operations = {item["operation_id"]: _operation_from_json(item) for item in snapshot["operations"]}
        account._refunded = set(snapshot["refunded"])
        last_at = snapshot["last_at"]
        account._last_at = datetime.fromisoformat(last_at) if last_at is not None else None
        return account
