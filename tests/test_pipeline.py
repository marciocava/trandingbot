from datetime import timedelta
from unittest.mock import patch

from collector_market import pipeline

from .conftest import T0


def test_sync_skips_open_candle_and_resumes(fake_source):
    src = fake_source(T0, 10)
    stored = []
    published = []
    now = T0 + timedelta(minutes=5, seconds=30)  # candle das T0+5 ainda aberto

    with (
        patch.object(pipeline.db, "latest_ts", return_value=None),
        patch.object(pipeline.db, "upsert_candles", side_effect=lambda conn, cs: stored.extend(cs) or len(cs)),
    ):
        n = pipeline.sync(None, src, "TEST", src.candles[0].timeframe, T0, on_new=published.extend, now=now)
    assert n == 5
    assert [c.close for c in stored] == [0.5, 1.5, 2.5, 3.5, 4.5]
    assert published == stored

    # segunda rodada continua do último gravado (regravando-o)
    with (
        patch.object(pipeline.db, "latest_ts", return_value=T0 + timedelta(minutes=4)),
        patch.object(pipeline.db, "upsert_candles", side_effect=lambda conn, cs: len(cs)),
    ):
        n = pipeline.sync(None, src, "TEST", src.candles[0].timeframe, T0, now=T0 + timedelta(minutes=8))
    assert src.calls[-1][0] == T0 + timedelta(minutes=4)
    assert n == 4  # 4, 5, 6, 7


def test_sync_clamps_to_source_lookback(fake_source):
    src = fake_source(T0, 10, lookback=timedelta(minutes=3))
    now = T0 + timedelta(minutes=10)
    with (
        patch.object(pipeline.db, "latest_ts", return_value=None),
        patch.object(pipeline.db, "upsert_candles", side_effect=lambda conn, cs: len(cs)),
    ):
        n = pipeline.sync(None, src, "TEST", src.candles[0].timeframe, T0 - timedelta(days=700), now=now)
    assert src.calls[-1][0] == now - timedelta(minutes=3)
    assert n == 3
