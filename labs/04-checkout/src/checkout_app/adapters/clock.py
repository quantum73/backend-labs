from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from checkout_app.application.ports import Clock


@dataclass(frozen=True)
class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


if TYPE_CHECKING:
    _clock: Clock = SystemClock()
