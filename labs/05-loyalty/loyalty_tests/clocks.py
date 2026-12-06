from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

T0 = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)


@dataclass
class FakeClock:
    """Время стоит на месте, пока тест не сдвинет его сам."""

    current: datetime = T0

    def now(self) -> datetime:
        return self.current

    def advance(self, delta: timedelta) -> None:
        self.current += delta


@dataclass
class TickingClock:
    """Каждый вызов now() на 1 мкс позже предыдущего: как настоящие часы, но детерминированно."""

    current: datetime = T0
    _step: timedelta = field(default=timedelta(microseconds=1), repr=False)

    def now(self) -> datetime:
        self.current += self._step
        return self.current
