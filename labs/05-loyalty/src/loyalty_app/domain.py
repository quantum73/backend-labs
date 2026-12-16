from dataclasses import dataclass
from datetime import datetime
from typing import Self
from uuid import UUID


@dataclass
class Account:
    customer_id: UUID
    _points: int = 0

    @classmethod
    def open(cls, customer_id: UUID) -> Self:
        return cls(customer_id=customer_id)

    def accrue(
        self,
        *,
        operation_id: str,  # noqa: ARG002 — станет lot_id партии (R1)
        points: int,
        at: datetime,  # noqa: ARG002 — нужен со сгоранием партий (R2)
        ttl_days: int = 365,  # noqa: ARG002 — нужен со сгоранием партий (R2)
    ) -> None:
        self._points += points

    def balance(self, *, at: datetime) -> int:  # noqa: ARG002 — нужен со сгоранием партий (R2)
        return self._points
