from dataclasses import dataclass
from datetime import datetime
from typing import Self
from uuid import UUID


@dataclass
class Account:
    customer_id: UUID

    @classmethod
    def open(cls, customer_id: UUID) -> Self:
        return cls(customer_id=customer_id)

    def balance(self, *, at: datetime) -> int:  # noqa: ARG002 — `at` из контракта, нужен со сгоранием партий (R2)
        return 0
