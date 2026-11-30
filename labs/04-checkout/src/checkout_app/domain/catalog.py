from dataclasses import dataclass

from checkout_app.domain.errors import InsufficientStockError
from checkout_app.domain.money import Money


@dataclass(frozen=True, slots=True)
class Product:
    sku: str
    price: Money
    stock: int

    def ensure_available(self, qty: int) -> None:
        if self.stock < qty:
            raise InsufficientStockError(sku=self.sku, requested=qty, available=self.stock)
