from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum


class Timeframe(StrEnum):
    M1 = "M1"
    M5 = "M5"
    M15 = "M15"
    H1 = "H1"
    D1 = "D1"

    @property
    def delta(self) -> timedelta:
        return {
            "M1": timedelta(minutes=1),
            "M5": timedelta(minutes=5),
            "M15": timedelta(minutes=15),
            "H1": timedelta(hours=1),
            "D1": timedelta(days=1),
        }[self.value]


@dataclass(frozen=True, slots=True)
class Candle:
    """Um candle OHLCV. `ts` é a abertura do candle, sempre em UTC."""

    source: str
    symbol: str
    timeframe: Timeframe
    ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    tick_volume: float | None = None

    def __post_init__(self) -> None:
        if self.ts.tzinfo is None:
            raise ValueError("Candle.ts precisa ter fuso (UTC)")
        if self.ts.utcoffset() != timedelta(0):
            object.__setattr__(self, "ts", self.ts.astimezone(UTC))

    def is_closed(self, now: datetime) -> bool:
        return self.ts + Timeframe(self.timeframe).delta <= now

    def to_dict(self) -> dict:
        d = asdict(self)
        d["timeframe"] = str(self.timeframe)
        d["ts"] = self.ts.isoformat()
        return d
