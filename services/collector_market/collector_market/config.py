from dataclasses import dataclass, field
from pathlib import Path

import yaml

from trbot_core.models import Timeframe


@dataclass(frozen=True)
class Instrument:
    source: str
    symbol: str
    timeframes: tuple[Timeframe, ...]
    backfill_days: int = 730


@dataclass
class CollectorConfig:
    poll_seconds: int = 60
    instruments: list[Instrument] = field(default_factory=list)


def load_config(path: str | Path) -> CollectorConfig:
    raw = yaml.safe_load(Path(path).read_text()) or {}
    instruments = [
        Instrument(
            source=i["source"],
            symbol=str(i["symbol"]),
            timeframes=tuple(Timeframe(t) for t in i.get("timeframes", ["M1"])),
            backfill_days=int(i.get("backfill_days", 730)),
        )
        for i in raw.get("instruments", [])
    ]
    return CollectorConfig(poll_seconds=int(raw.get("poll_seconds", 60)), instruments=instruments)
