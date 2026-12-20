from datetime import UTC, datetime, timedelta, timezone

import pytest

from trbot_core.models import Candle, Timeframe


def test_candle_requires_timezone_and_normalizes_to_utc():
    with pytest.raises(ValueError):
        Candle("x", "Y", Timeframe.M1, datetime(2026, 1, 1), 1, 1, 1, 1, 1)
    brt = timezone(timedelta(hours=-3))
    c = Candle("x", "Y", Timeframe.M1, datetime(2026, 1, 2, 9, 0, tzinfo=brt), 1, 1, 1, 1, 1)
    assert c.ts == datetime(2026, 1, 2, 12, 0, tzinfo=UTC)


def test_is_closed():
    ts = datetime(2026, 1, 2, 12, 0, tzinfo=UTC)
    c = Candle("x", "Y", Timeframe.M5, ts, 1, 1, 1, 1, 1)
    assert not c.is_closed(ts + timedelta(minutes=4, seconds=59))
    assert c.is_closed(ts + timedelta(minutes=5))
