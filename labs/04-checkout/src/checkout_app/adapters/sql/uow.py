from dataclasses import dataclass, field
from types import TracebackType
from typing import TYPE_CHECKING, Self

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncTransaction

from checkout_app.adapters.sql.repositories import SqlOrderRepository, SqlProductRepository, SqlPromotionRepository

if TYPE_CHECKING:
    from checkout_app.application.ports import UnitOfWork


@dataclass
class SqlUnitOfWork:
    """
    Одно соединение и одна транзакция на сценарий. Без commit() - откат, соединение возвращается в пул всегда.
    """

    engine: AsyncEngine
    _conn: AsyncConnection | None = field(default=None, init=False)
    _tx: AsyncTransaction | None = field(default=None, init=False)

    def _connection(self) -> AsyncConnection:
        if self._conn is None:
            raise RuntimeError("SqlUnitOfWork is used outside 'async with'")
        return self._conn

    @property
    def products(self) -> SqlProductRepository:
        return SqlProductRepository(self._connection())

    @property
    def promotions(self) -> SqlPromotionRepository:
        return SqlPromotionRepository(self._connection())

    @property
    def orders(self) -> SqlOrderRepository:
        return SqlOrderRepository(self._connection())

    async def __aenter__(self) -> Self:
        conn = await self.engine.connect()
        try:
            self._tx = await conn.begin()
        except BaseException:
            await conn.close()
            raise

        self._conn = conn
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        conn, tx = self._connection(), self._tx
        self._conn = self._tx = None
        try:
            if tx is not None and tx.is_active:  # не закоммичено или упало - откатываем
                await tx.rollback()
        finally:
            await conn.close()

    async def commit(self) -> None:
        if self._tx is None:
            raise RuntimeError("SqlUnitOfWork is used outside 'async with'")
        await self._tx.commit()


if TYPE_CHECKING:

    def _conforms_to_port(engine: AsyncEngine) -> UnitOfWork:
        return SqlUnitOfWork(engine)
