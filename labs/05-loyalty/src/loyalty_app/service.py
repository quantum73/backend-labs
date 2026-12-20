from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncEngine

from loyalty_app.clock import Clock
from loyalty_app.db import SqlAccountRepository
from loyalty_app.domain import MAX_TTL_DAYS, Account, Allocation


@dataclass(frozen=True, slots=True)
class _Locked:
    account: Account
    at: datetime


@dataclass
class LoyaltyService:
    engine: AsyncEngine
    clock: Clock

    @asynccontextmanager
    async def _locked(self, customer_id: UUID) -> AsyncIterator[_Locked]:
        """
        Одна транзакция: заблокировать → взять время → применить (тело with) → сохранить.

        Время берётся после lock, потому что операция, которая ждала блокировку, получает время позже того,
        кто её держал, и не падает с OutOfOrderOperationError.
        Исключение в теле with не доходит до save, а engine.begin() откатывает транзакцию.
        """
        async with self.engine.begin() as conn:
            repo = SqlAccountRepository(conn)
            account = await repo.lock(customer_id)

            yield _Locked(account, self.clock.now())

            await repo.save(account)

    async def accrue(
        self,
        customer_id: UUID,
        *,
        operation_id: str,
        points: int,
        ttl_days: int = MAX_TTL_DAYS,
    ) -> None:
        async with self._locked(customer_id) as locked:
            locked.account.accrue(
                operation_id=operation_id,
                points=points,
                at=locked.at,
                ttl_days=ttl_days,
            )

    async def spend(self, customer_id: UUID, *, operation_id: str, points: int) -> list[Allocation]:
        async with self._locked(customer_id) as locked:
            res = locked.account.spend(
                operation_id=operation_id,
                points=points,
                at=locked.at,
            )

        return res

    async def refund(self, customer_id: UUID, *, operation_id: str, spend_operation_id: str) -> int:
        async with self._locked(customer_id) as locked:
            res = locked.account.refund(
                operation_id=operation_id,
                spend_operation_id=spend_operation_id,
                at=locked.at,
            )

        return res

    async def balance(self, customer_id: UUID) -> int:
        async with self.engine.connect() as conn:
            repo = SqlAccountRepository(conn)
            account = await repo.get(customer_id)

        return 0 if account is None else account.balance(at=self.clock.now())
