import json
from datetime import UTC, datetime, timedelta

from collector_market.cli import recent_only
from trbot_core.bus import Bus
from trbot_core.models import Candle, Timeframe


class StubRedis:
    def __init__(self):
        self.published, self.kv = [], {}

    def pipeline(self):
        return self

    def publish(self, channel, msg):
        self.published.append((channel, json.loads(msg)))

    def set(self, k, v):
        self.kv[k] = v

    def execute(self):
        pass


def test_recent_only_publishes_live_candles_and_last_ts():
    r = StubRedis()
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    old = Candle("mt5", "WIN$", Timeframe.M1, now - timedelta(days=1), 1, 1, 1, 1, 1)
    new = Candle("mt5", "WIN$", Timeframe.M1, now - timedelta(minutes=1), 1, 1, 1, 2, 1)
    recent_only(Bus(r))([old, new])
    assert [p[0] for p in r.published] == ["market:candles:mt5:WIN$:M1"]
    assert r.published[0][1]["close"] == 2
    assert r.kv["market:last:mt5:WIN$:M1"] == new.ts.isoformat()
