from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import Column, MetaData, Table, Uuid, select, update
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import AsyncConnection

from loyalty_app.domain import Account

metadata = MetaData()

accounts = Table(
    "accounts",
    metadata,
    Column("customer_id", Uuid, primary_key=True),
    Column("state", JSONB, nullable=False),
)


@dataclass
class SqlAccountRepository:
    conn: AsyncConnection

    async def get(self, *, customer_id: UUID) -> Account | None:
        state: dict[str, Any] | None = (
            await self.conn.execute(select(accounts.c.state).where(accounts.c.customer_id == customer_id))
        ).scalar_one_or_none()
        if state is None:
            return None

        return Account.from_snapshot(state)

    async def lock(self, *, customer_id: UUID) -> Account:
        snapshot = Account.open(customer_id).to_snapshot()
        insert_stmt = (
            insert(accounts)
            .values(customer_id=customer_id, state=snapshot)
            .on_conflict_do_nothing(index_elements=["customer_id"])
        )
        await self.conn.execute(insert_stmt)

        state = (
            await self.conn.execute(
                select(accounts.c.state).where(accounts.c.customer_id == customer_id).with_for_update()
            )
        ).scalar_one()
        return Account.from_snapshot(state)

    async def save(self, *, account: Account) -> None:
        snapshot = account.to_snapshot()
        await self.conn.execute(
            update(accounts).where(accounts.c.customer_id == account.customer_id).values(state=snapshot)
        )
