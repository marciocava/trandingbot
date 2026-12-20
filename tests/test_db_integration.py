"""Roda contra um TimescaleDB de verdade (no CI e com TEST_DATABASE_URL local)."""

from datetime import timedelta

import pytest

from trbot_core import db
from trbot_core.models import Candle, Timeframe

from .conftest import T0

pytestmark = pytest.mark.integration


def _c(i, close=1.0):
    return Candle("binance", "BTCUSDT", Timeframe.M1, T0 + timedelta(minutes=i), 1, 2, 0.5, close, 10, 3)


def test_migrations_are_idempotent(pg_conn):
    assert db.apply_migrations(pg_conn) == []
    hyper = pg_conn.execute(
        "SELECT count(*) FROM timescaledb_information.hypertables WHERE hypertable_name = 'candles'"
    ).fetchone()[0]
    assert hyper == 1


def test_upsert_latest_and_fetch(pg_conn):
    assert db.latest_ts(pg_conn, "binance", "BTCUSDT", Timeframe.M1) is None
    assert db.upsert_candles(pg_conn, [_c(i) for i in range(5)]) == 5
    # regravar o último com outro fechamento não duplica
    db.upsert_candles(pg_conn, [_c(4, close=9.0)])
    assert db.latest_ts(pg_conn, "binance", "BTCUSDT", Timeframe.M1) == T0 + timedelta(minutes=4)
    rows = db.fetch_candles(pg_conn, "binance", "BTCUSDT", Timeframe.M1, T0, T0 + timedelta(hours=1))
    assert len(rows) == 5 and rows[-1].close == 9.0 and rows[0].tick_volume == 3


def test_full_backfill_with_fake_bridge(pg_conn):
    """Ponte falsa via HTTP -> cliente -> pipeline -> TimescaleDB."""
    import threading
    from http.server import HTTPServer

    import bridge

    from collector_market.pipeline import sync
    from collector_market.sources.mt5_bridge import Mt5BridgeSource

    srv = HTTPServer(("127.0.0.1", 0), bridge.make_handler(bridge.FakeClient(), None))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        src = Mt5BridgeSource(f"http://127.0.0.1:{srv.server_address[1]}")
        n = sync(pg_conn, src, "WIN$", Timeframe.M5, T0, T0 + timedelta(days=3), now=T0 + timedelta(days=30))
        # 3 dias úteis (seg-qua) x 9 h de pregão sintético x 12 candles/h
        assert n == 3 * 9 * 12
        again = sync(pg_conn, src, "WIN$", Timeframe.M5, T0, T0 + timedelta(days=3), now=T0 + timedelta(days=30))
        assert again == 1  # só regrava o último
        total = pg_conn.execute("SELECT count(*) FROM candles WHERE symbol = 'WIN$'").fetchone()[0]
        assert total == n
    finally:
        srv.shutdown()
