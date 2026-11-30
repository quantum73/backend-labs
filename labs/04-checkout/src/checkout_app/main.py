import functools
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import create_async_engine

from checkout_app.adapters.clock import SystemClock
from checkout_app.adapters.notifier import HttpNotifier
from checkout_app.adapters.sql.tables import metadata
from checkout_app.adapters.sql.uow import SqlUnitOfWork
from checkout_app.application.cancel_order import CancelOrderHandler
from checkout_app.application.get_order import GetOrderHandler
from checkout_app.application.place_order import PlaceOrderHandler
from checkout_app.entrypoints.http import routes
from checkout_app.entrypoints.http.errors import install_error_handlers
from checkout_app.entrypoints.http.routes import Handlers
from checkout_app.settings import CheckoutSettings


def create_app(
    settings: CheckoutSettings,
    *,
    notifier_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    """
    Контракт для тестов (не меняется до конца лабы):
    - settings — настройки, собранные снаружи;
    - notifier_transport — транспорт httpx для сервиса уведомлений. None — настоящая сеть,
      в тестах — фейковый сервис уведомлений.
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_async_engine(settings.database_url.get_secret_value(), pool_size=settings.db_pool_size)
        async with engine.begin() as conn:
            await conn.run_sync(metadata.create_all)

        client = httpx.AsyncClient(base_url=settings.notifier_url, transport=notifier_transport)
        uow_factory = functools.partial(SqlUnitOfWork, engine)
        clock = SystemClock()
        handlers = Handlers(
            place=PlaceOrderHandler(
                uow_factory=uow_factory,
                notifier=HttpNotifier(
                    client=client,
                    timeout_s=settings.notifier_timeout_s,
                ),
                clock=clock,
                new_id=uuid.uuid4,
            ),
            cancel=CancelOrderHandler(uow_factory=uow_factory, clock=clock),
            get=GetOrderHandler(uow_factory=uow_factory),
        )

        app.state.handlers = handlers
        try:
            yield
        finally:
            await client.aclose()
            await engine.dispose()

    app = FastAPI(title="Checkout API", version="1.0.0", lifespan=lifespan)
    install_error_handlers(app)
    app.include_router(routes.router)
    return app
