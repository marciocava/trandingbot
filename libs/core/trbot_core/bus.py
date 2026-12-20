"""Publicação no Redis: o canal de tempo real entre os serviços."""

import json

import redis

from .models import Candle


def candle_channel(c: Candle) -> str:
    return f"market:candles:{c.source}:{c.symbol}:{c.timeframe}"


def last_key(source: str, symbol: str, timeframe: str) -> str:
    return f"market:last:{source}:{symbol}:{timeframe}"


class Bus:
    def __init__(self, client: redis.Redis):
        self.r = client

    @classmethod
    def from_url(cls, url: str) -> "Bus":
        return cls(redis.Redis.from_url(url, decode_responses=True))

    def publish_candles(self, candles: list[Candle]) -> None:
        """Publica cada candle fechado e guarda o último horário visto (usado
        depois pelo risk-manager para detectar feed parado)."""
        if not candles:
            return
        pipe = self.r.pipeline()
        for c in candles:
            pipe.publish(candle_channel(c), json.dumps(c.to_dict()))
        last = max(candles, key=lambda c: c.ts)
        pipe.set(last_key(last.source, last.symbol, str(last.timeframe)), last.ts.isoformat())
        pipe.execute()
