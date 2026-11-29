import uuid
from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response

from checkout_app.application.cancel_order import CancelOrder, CancelOrderHandler
from checkout_app.application.get_order import GetOrderHandler
from checkout_app.application.place_order import PlaceOrderHandler
from checkout_app.entrypoints.http.schemas import CheckoutRequest, OrderOut

router = APIRouter()


@dataclass(frozen=True)
class Handlers:
    place: PlaceOrderHandler
    cancel: CancelOrderHandler
    get: GetOrderHandler


async def get_handlers(request: Request) -> Handlers:
    handlers = request.app.state.handlers
    assert isinstance(handlers, Handlers)  # noqa: S101
    return handlers


HandlersDep = Annotated[Handlers, Depends(get_handlers)]


@router.post("/v1/checkout", status_code=201)
async def checkout(body: CheckoutRequest, handlers: HandlersDep, response: Response) -> OrderOut:
    order = await handlers.place(body.to_command())
    response.headers["Location"] = f"/v1/orders/{order.id}"
    return OrderOut.from_order(order)


@router.get("/v1/orders/{order_id}", status_code=200)
async def get_order_by_id(order_id: uuid.UUID, handlers: HandlersDep) -> OrderOut:
    return OrderOut.from_order(await handlers.get(order_id))


@router.post("/v1/orders/{order_id}/cancel", status_code=200)
async def cancel_order(order_id: uuid.UUID, handlers: HandlersDep) -> OrderOut:
    return OrderOut.from_order(await handlers.cancel(CancelOrder(order_id=order_id)))
