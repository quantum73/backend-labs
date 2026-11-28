from dataclasses import dataclass
from typing import Self

MIN_PERCENT_VALUE = 1
MAX_PERCENT_VALUE = 100


@dataclass(frozen=True, slots=True, order=True)
class Money:
    kopecks: int

    def __post_init__(self) -> None:
        if self.kopecks < 0:
            raise ValueError(f"Money cannot be negative: {self.kopecks}")

    @classmethod
    def zero(cls) -> Self:
        return cls(0)

    def __add__(self, other: Money) -> Money:
        if not isinstance(other, Money):
            return NotImplemented

        return Money(self.kopecks + other.kopecks)

    def __sub__(self, other: Money) -> Money:
        if not isinstance(other, Money):
            return NotImplemented

        return Money(self.kopecks - other.kopecks)

    def __mul__(self, factor: int) -> Money:
        if not isinstance(factor, int):
            return NotImplemented

        return Money(self.kopecks * factor)

    __rmul__ = __mul__

    def percent(self, p: int) -> Money:
        return Percent(p).of(self)


@dataclass(frozen=True, slots=True)
class Percent:
    value: int

    def __post_init__(self) -> None:
        if not MIN_PERCENT_VALUE <= self.value <= MAX_PERCENT_VALUE:
            raise ValueError(f"Percent must be within {MIN_PERCENT_VALUE}..{MAX_PERCENT_VALUE}, got {self.value}")

    def of(self, amount: Money) -> Money:
        return Money(amount.kopecks * self.value // 100)
