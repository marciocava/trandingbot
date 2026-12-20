import json
from datetime import UTC, datetime, timedelta

import httpx
import pandas as pd

from collector_market.sources.binance import BinanceSource
from collector_market.sources.mt5_bridge import Mt5BridgeSource
from collector_market.sources.yahoo import YahooSource
from trbot_core.models import Timeframe

from .conftest import T0


def test_binance_paginates_until_end():
    start_ms = int(T0.timestamp() * 1000)
    calls = []

    def handler(request: httpx.Request):
        q = dict(request.url.params)
        calls.append(q)
        st = int(q["startTime"])
        end = int(q["endTime"])
        limit = int(q["limit"])
        rows = []
        t = st
        while t <= end and len(rows) < limit:
            rows.append([t, "1", "2", "0.5", "1.5", "10", t + 59999, "0", 7])
            t += 60000
        return httpx.Response(200, json=rows)

    client = httpx.Client(transport=httpx.MockTransport(handler), base_url="https://x")
    src = BinanceSource(client=client)
    out = list(src.fetch("BTCUSDT", Timeframe.M1, T0, T0 + timedelta(minutes=2500)))
    assert len(out) == 2500
    assert len(calls) == 3
    assert out[0].ts == T0 and out[-1].ts == T0 + timedelta(minutes=2499)
    assert int(calls[1]["startTime"]) == start_ms + 1000 * 60000
    assert out[0].tick_volume == 7


def test_mt5_bridge_client_chunks_and_prefers_real_volume():
    seen = []

    def handler(request: httpx.Request):
        q = dict(request.url.params)
        seen.append(q)
        assert request.headers["X-Bridge-Token"] == "tok"
        s = datetime.fromisoformat(q["start"])
        rates = [
            {
                "time": int(s.timestamp()),
                "open": 1,
                "high": 2,
                "low": 0.5,
                "close": 1.5,
                "tick_volume": 5,
                "real_volume": 0,
            },
            {
                "time": int(s.timestamp()) + 60,
                "open": 1,
                "high": 2,
                "low": 0.5,
                "close": 1.5,
                "tick_volume": 5,
                "real_volume": 42,
            },
        ]
        return httpx.Response(200, content=json.dumps({"rates": rates}))

    client = httpx.Client(
        transport=httpx.MockTransport(handler), base_url="https://x", headers={"X-Bridge-Token": "tok"}
    )
    src = Mt5BridgeSource("https://x", client=client)
    out = list(src.fetch("WIN$", Timeframe.M1, T0, T0 + timedelta(days=45)))
    assert len(seen) == 3  # 20 + 20 + 5 dias
    assert len(out) == 6
    assert out[0].volume == 5 and out[1].volume == 42


def test_yahoo_windows_and_utc_conversion():
    calls = []

    def download(symbol, start, end, interval, **kw):
        calls.append((start, end, interval))
        idx = pd.date_range(start, periods=3, freq="1min").tz_convert("America/New_York")
        return pd.DataFrame(
            {
                "Open": [1, 2, 3],
                "High": [1, 2, 3],
                "Low": [1, 2, 3],
                "Close": [1, 2, float("nan")],
                "Adj Close": [1, 2, 3],
                "Volume": [1, 1, 1],
            },
            index=idx,
        )

    src = YahooSource(download=download)
    out = list(src.fetch("NQ=F", Timeframe.M1, T0, T0 + timedelta(days=10)))
    assert [c[1] - c[0] for c in calls] == [timedelta(days=7), timedelta(days=3)]
    assert len(out) == 4  # 2 válidos por janela (o NaN é descartado)
    assert out[0].ts == T0 and out[0].ts.tzinfo == UTC
    assert src.max_lookback(Timeframe.M1) == timedelta(days=29)
