from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Protocol

from trbot_core.models import Candle, Timeframe


class Source(Protocol):
    name: str

    def max_lookback(self, timeframe: Timeframe) -> timedelta | None:
        """Até quanto tempo atrás a fonte devolve dados; None = sem limite conhecido."""
        ...

    def fetch(self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime) -> Iterator[Candle]:
        """Candles com abertura em [start, end), em ordem crescente, UTC."""
        ...
