"""Klines públicos da Binance (sem chave de API)."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import httpx

from trbot_core.models import Candle, Timeframe

INTERVALS = {Timeframe.M1: "1m", Timeframe.M5: "5m", Timeframe.M15: "15m", Timeframe.H1: "1h", Timeframe.D1: "1d"}
LIMIT = 1000


class BinanceSource:
    name = "binance"

    def __init__(self, base_url: str = "https://api.binance.com", client: httpx.Client | None = None):
        self.client = client or httpx.Client(base_url=base_url, timeout=30)

    def max_lookback(self, timeframe: Timeframe) -> timedelta | None:
        return None

    def fetch(self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime) -> Iterator[Candle]:
        cursor = int(start.timestamp() * 1000)
        end_ms = int(end.timestamp() * 1000)
        step = int(timeframe.delta.total_seconds() * 1000)
        while cursor < end_ms:
            resp = self.client.get(
                "/api/v3/klines",
                params={
                    "symbol": symbol,
                    "interval": INTERVALS[timeframe],
                    "startTime": cursor,
                    "endTime": end_ms - 1,
                    "limit": LIMIT,
                },
            )
            resp.raise_for_status()
            rows = resp.json()
            if not rows:
                break
            for r in rows:
                # [open_time, open, high, low, close, volume, close_time, quote_vol, trades, ...]
                yield Candle(
                    source=self.name,
                    symbol=symbol,
                    timeframe=timeframe,
                    ts=datetime.fromtimestamp(r[0] / 1000, UTC),
                    open=float(r[1]),
                    high=float(r[2]),
                    low=float(r[3]),
                    close=float(r[4]),
                    volume=float(r[5]),
                    tick_volume=float(r[8]),
                )
            cursor = rows[-1][0] + step
            if len(rows) < LIMIT:
                break
