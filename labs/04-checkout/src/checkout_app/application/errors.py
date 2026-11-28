import uuid


class ApplicationError(Exception):
    """Базовая ошибка слоя application."""


class OrderNotFoundError(ApplicationError):
    def __init__(self, *, order_id: uuid.UUID) -> None:
        super().__init__(str(order_id))
        self.order_id = order_id
