from dataclasses import dataclass
from typing import Any

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from checkout_app.application.errors import ApplicationError, OrderNotFoundError
from checkout_app.application.ports import ConcurrencyConflictError, StoredDataError
from checkout_app.domain.errors import (
    DomainError,
    InsufficientStockError,
    OrderNotCancellableError,
    PromoAlreadyUsedError,
    PromoExhaustedError,
    PromoExpiredError,
    PromoMinSubtotalError,
    PromoNotFoundError,
    QuantityLimitExceededError,
    UnknownProductError,
)

TYPE_BASE = "https://errors.checkout.example/"
VALIDATION_ERROR_SLUG, VALIDATION_ERROR_TITLE = "validation-error", "Request validation failed"

logger = structlog.get_logger()


def problem(status: int, slug: str, title: str, detail: str | None = None, **extensions: Any) -> JSONResponse:
    body: dict[str, Any] = {"type": TYPE_BASE + slug, "title": title, "status": status}
    if detail:
        body["detail"] = detail
    return JSONResponse(body | extensions, status_code=status, media_type="application/problem+json")


@dataclass(frozen=True)
class ProblemSpec:
    status: int
    slug: str
    title: str


PROBLEMS: dict[type[Exception], ProblemSpec] = {
    QuantityLimitExceededError: ProblemSpec(422, "quantity-limit", "Too many units of one product"),
    InsufficientStockError: ProblemSpec(409, "insufficient-stock", "Not enough stock"),
    PromoExpiredError: ProblemSpec(422, "promo-expired", "Promo code expired"),
    PromoMinSubtotalError: ProblemSpec(422, "promo-min-subtotal", "Order is too small for this promo code"),
    PromoAlreadyUsedError: ProblemSpec(409, "promo-already-used", "Promo code already used by this customer"),
    PromoExhaustedError: ProblemSpec(409, "promo-exhausted", "Promo code usage limit reached"),
    OrderNotCancellableError: ProblemSpec(409, "order-not-cancellable", "Order cannot be cancelled"),
    UnknownProductError: ProblemSpec(422, "unknown-sku", "Unknown product"),
    PromoNotFoundError: ProblemSpec(422, "promo-not-found", "Promo code not found"),
    OrderNotFoundError: ProblemSpec(404, "order-not-found", "Order not found"),
    ConcurrencyConflictError: ProblemSpec(409, "concurrent-modification", "Order was modified concurrently"),
}


async def _problem_handler(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, (DomainError, ApplicationError))  # noqa: S101
    spec = PROBLEMS[type(exc)]
    return problem(spec.status, spec.slug, spec.title, str(exc))


async def _stored_error_handler(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StoredDataError)  # noqa: S101
    logger.error("stored_data_error", table=exc.table, key=exc.key, field=exc.field, value=exc.value)
    return problem(500, "internal-error", "Internal server error")


async def _validation_error_handler(_: Request, exc: Exception) -> JSONResponse:
    """
    RequestValidationError:
    - 422 статус код;
    - slug = validation-error;
    - errors = [{loc, msg, type}] (без input!);
    """
    assert isinstance(exc, RequestValidationError)  # noqa: S101
    errors = [{"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
    return problem(422, VALIDATION_ERROR_SLUG, VALIDATION_ERROR_TITLE, errors=errors)


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(DomainError, _problem_handler)
    app.add_exception_handler(ApplicationError, _problem_handler)
    app.add_exception_handler(StoredDataError, _stored_error_handler)
    app.add_exception_handler(RequestValidationError, _validation_error_handler)
