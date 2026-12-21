"""Cliente HTTP da ponte MT5 (bridge_mt5). WIN$ e WDO$ vêm daqui."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import httpx

from trbot_core.models import Candle, Timeframe

# A ponte devolve no máximo isto por pedido; o cliente quebra o período.
CHUNK = timedelta(days=20)


class Mt5BridgeSource:
    name = "mt5"

    def __init__(self, base_url: str, token: str = "", client: httpx.Client | None = None):
        headers = {"X-Bridge-Token": token} if token else {}
        self.client = client or httpx.Client(base_url=base_url, timeout=httpx.Timeout(120, connect=10), headers=headers)

    def max_lookback(self, timeframe: Timeframe) -> timedelta | None:
        return None  # limitado pelo histórico da corretora no terminal

    def health(self) -> dict:
        r = self.client.get("/health")
        r.raise_for_status()
        return r.json()

    def fetch(self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime) -> Iterator[Candle]:
        cur = start
        while cur < end:
            stop = min(cur + CHUNK, end)
            r = self.client.get(
                "/rates",
                params={
                    "symbol": symbol,
                    "timeframe": str(timeframe),
                    "start": cur.astimezone(UTC).isoformat(),
                    "end": stop.astimezone(UTC).isoformat(),
                },
            )
            r.raise_for_status()
            for row in r.json()["rates"]:
                ts = datetime.fromtimestamp(row["time"], UTC)
                if not (start <= ts < end):
                    continue
                real = float(row.get("real_volume") or 0)
                ticks = float(row.get("tick_volume") or 0)
                yield Candle(
                    source=self.name,
                    symbol=symbol,
                    timeframe=timeframe,
                    ts=ts,
                    open=float(row["open"]),
                    high=float(row["high"]),
                    low=float(row["low"]),
                    close=float(row["close"]),
                    volume=real if real > 0 else ticks,
                    tick_volume=ticks,
                )
            cur = stop
