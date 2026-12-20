"""
Небольшой код вокруг баллов лояльности из бывшего зоопарка нестабильных тестов (часть 3).
Тесты к нему когда-то падали через раз; пять из шести починок — здесь, в коде: часы, глобальное состояние,
общий список, фоновая задача без ожидания, порядок множества. Рецепты и причины — в описании PR лабы 5.
"""

import asyncio
import random
from dataclasses import dataclass, field, replace
from datetime import date

# --- Z1 ---


def days_until_expiry(expires_on: date, *, today: date) -> int:
    """
    Сколько дней до сгорания партии.
    "Сегодня" передаёт вызывающий код. Только он знает, в каком поясе считать.
    Функция не читает часы и пояс процесса, поэтому результат не зависит от `TZ` и момента запуска.
    """
    return (expires_on - today).days


# --- Z2 ---


@dataclass(frozen=True, slots=True)
class Settings:
    """Настройки начисления. Неизменяемые и передаются явно: общего состояния между вызовами нет."""

    bonus_rate: int = 1


def configure(settings: Settings, **overrides: int) -> Settings:
    """Новые настройки с переопределёнными значениями; исходные не меняются."""
    return replace(settings, **overrides)


def bonus_rate(settings: Settings) -> int:
    """Сколько баллов начислять за рубль покупки."""
    return settings.bonus_rate


# --- Z3 ---


@dataclass
class Event:
    name: str
    customer: str


@dataclass
class InMemoryEventBus:
    """Шина в памяти: у каждого экземпляра свой список событий."""

    published: list[Event] = field(default_factory=list)

    def publish(self, event: Event) -> None:
        self.published.append(event)


def accrue_and_notify(bus: InMemoryEventBus, customer: str) -> None:
    bus.publish(Event("points_accrued", customer))


# --- Z4 ---


class BackgroundSync:
    """Фоновая синхронизация баланса с внешним сервисом."""

    def __init__(self) -> None:
        self.synced = False
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def wait(self) -> None:
        """Дождаться конца синхронизации: ждать нужно событие, а не угаданное время."""
        if self._task is None:
            raise RuntimeError("sync is not started")
        await self._task

    async def _run(self) -> None:
        await asyncio.sleep(random.uniform(0, 0.02))
        self.synced = True


# --- Z5 ---


def tier_badges(points: int) -> list[str]:
    """Значки уровня для витрины, от младшего к старшему.

    Порядок — часть контракта: витрина рисует значки как есть. Поэтому список, а не множество:
    порядок обхода `set` строк зависит от `PYTHONHASHSEED`.
    """
    badges = ["member"]
    if points >= 1_000:
        badges.append("silver")
    if points >= 10_000:
        badges.append("gold")
    return badges


# --- Z6 ---


def total_accrual(purchases_kopecks: list[int]) -> int:
    """Баллы за покупки: 1 балл за полные 100 рублей. Пустая покупка — ошибка в данных."""
    if any(amount <= 0 for amount in purchases_kopecks):
        raise ValueError("purchase amount must be positive")
    return sum(amount // 10_000 for amount in purchases_kopecks)
