from uuid import UUID


class DomainError(Exception):
    """Базовая ошибка домена."""


class QuantityLimitExceededError(DomainError):
    def __init__(self, *, sku: str, quantity: int, limit: int) -> None:
        super().__init__(f"{sku}: {quantity} > {limit}")
        self.sku, self.quantity, self.limit = sku, quantity, limit


class InsufficientStockError(DomainError):
    def __init__(self, *, sku: str, requested: int, available: int) -> None:
        super().__init__(f"{sku}: requested {requested}, available {available}")
        self.sku, self.requested, self.available = sku, requested, available


class PromoExpiredError(DomainError):
    def __init__(self, *, code: str) -> None:
        super().__init__(code)
        self.code = code


class PromoMinSubtotalError(DomainError):
    def __init__(self, *, code: str, min_subtotal_kopecks: int) -> None:
        super().__init__(f"minimum {min_subtotal_kopecks} kopecks")
        self.code, self.min_subtotal_kopecks = code, min_subtotal_kopecks


class PromoAlreadyUsedError(DomainError):
    def __init__(self, *, code: str) -> None:
        super().__init__(code)
        self.code = code


class PromoExhaustedError(DomainError):
    def __init__(self, *, code: str) -> None:
        super().__init__(code)
        self.code = code


class OrderNotCancellableError(DomainError):
    def __init__(self, *, order_id: UUID, reason: str) -> None:
        super().__init__(reason)
        self.order_id, self.reason = order_id, reason


class UnknownProductError(DomainError):
    def __init__(self, *, skus: list[str]) -> None:
        super().__init__(", ".join(sorted(skus)))
        self.skus = skus


class PromoNotFoundError(DomainError):
    def __init__(self, *, code: str) -> None:
        super().__init__(code)
        self.code = code
