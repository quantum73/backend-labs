from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Self
from uuid import UUID

MAX_POINTS = 100_000


class DomainError(Exception):
    """Нарушение правила счёта баллов."""


class InvalidPointsError(DomainError):
    def __init__(self, points: int) -> None:
        super().__init__(f"points must be within 1..{MAX_POINTS}, got {points}")
        self.points = points


@dataclass
class Lot:
    points: int
    accrued_at: datetime
    expires_at: datetime


@dataclass
class Account:
    customer_id: UUID
    _lots: list[Lot] = field(default_factory=list)

    @classmethod
    def open(cls, customer_id: UUID) -> Self:
        return cls(customer_id=customer_id)

    def accrue(
        self,
        *,
        operation_id: str,  # noqa: ARG002 — станет lot_id партии (R1)
        points: int,
        at: datetime,
        ttl_days: int = 365,
    ) -> None:
        if not 1 <= points <= MAX_POINTS:
            raise InvalidPointsError(points)
        self._lots.append(Lot(points=points, accrued_at=at, expires_at=at + timedelta(days=ttl_days)))

    def balance(self, *, at: datetime) -> int:
        return sum(lot.points for lot in self._lots if lot.accrued_at <= at < lot.expires_at)
