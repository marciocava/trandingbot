import os
from datetime import UTC, datetime, timedelta

import pytest

from trbot_core.models import Candle, Timeframe


class FakeSource:
    """Fonte em memória: candles de 1 min com fechamento = índice."""

    name = "fake"

    def __init__(self, start: datetime, n: int, lookback: timedelta | None = None):
        self.candles = [
            Candle("fake", "TEST", Timeframe.M1, start + timedelta(minutes=i), i, i + 1, i - 1, i + 0.5, 10)
            for i in range(n)
        ]
        self.lookback = lookback
        self.calls: list[tuple[datetime, datetime]] = []

    def max_lookback(self, timeframe):
        return self.lookback

    def fetch(self, symbol, timeframe, start, end):
        self.calls.append((start, end))
        return iter([c for c in self.candles if start <= c.ts < end])


@pytest.fixture
def fake_source():
    return FakeSource


@pytest.fixture
def pg_conn():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL não definido")
    from trbot_core import db

    conn = db.connect(url)
    db.apply_migrations(conn)
    conn.execute(
        "TRUNCATE candles, econ_events, macro_series, macro_expectations,"
        " bot_orders, bot_deals, bot_backtests, bot_backtest_trades, bot_state, bot_decisions"
    )
    conn.commit()
    yield conn
    conn.close()


T0 = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)  # segunda-feira, 09:00 em Brasília
