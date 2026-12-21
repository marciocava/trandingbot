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


def test_macro_tables_views_and_functions(pg_conn):
    from datetime import UTC, date, datetime

    from collector_market.macro import store
    from collector_market.macro.models import EconEvent, Expectation, MacroPoint

    ev = EconEvent(
        "forexfactory",
        "USD|CPI|2027-01-13",
        datetime(2027, 1, 13, 13, 30, tzinfo=UTC),
        "USD",
        "CPI m/m",
        "High",
        "0.3%",
        "0.2%",
    )
    assert store.upsert_events(pg_conn, [ev, ev]) == 1
    # regravar sem consenso não apaga o que já havia
    store.upsert_events(pg_conn, [EconEvent(ev.source, ev.event_key, ev.ts, "USD", "CPI m/m", "High")])
    assert pg_conn.execute("SELECT forecast FROM econ_events").fetchone()[0] == "0.3%"

    store.upsert_points(pg_conn, [MacroPoint("ipca_mensal", datetime(2026, 11, 1, 3, tzinfo=UTC), 0.39)])
    store.upsert_expectations(
        pg_conn,
        [
            Expectation("IPCA", date(2026, 11, 1), date(2026, 11, 20), 0.30),
            Expectation("IPCA", date(2026, 11, 1), date(2026, 12, 5), 0.33),  # último Focus antes do dia 10/12
            Expectation("IPCA", date(2026, 11, 1), date(2026, 12, 12), 0.39),  # depois da divulgação: ignorado
        ],
    )
    row = pg_conn.execute("SELECT divulgado, consenso_focus, surpresa FROM v_ipca_surpresa").fetchone()
    assert row[0] == 0.39 and row[1] == 0.33 and float(row[2]) == 0.06

    phase = lambda ts: pg_conn.execute("SELECT trbot_session_phase(%s)", (ts,)).fetchone()[0]  # noqa: E731
    assert phase(datetime(2026, 12, 21, 12, 30, tzinfo=UTC)).startswith("Abertura dos futuros")  # 9h30 BRT
    assert phase(datetime(2026, 12, 21, 14, 0, tzinfo=UTC)).startswith("À vista")  # 11h BRT, NY ainda fechada
    assert phase(datetime(2026, 12, 21, 14, 45, tzinfo=UTC)).startswith("Nova York")  # 9h45 em NY
    assert phase(datetime(2026, 7, 21, 13, 45, tzinfo=UTC)).startswith("Nova York")  # verão americano
    assert phase(datetime(2026, 12, 19, 15, 0, tzinfo=UTC)) == "Fim de semana"
    pg_conn.commit()


def test_rolling_corr(pg_conn):
    import math

    a = [
        Candle("mt5", "WIN$", Timeframe.M1, T0 + timedelta(minutes=i), 1, 1, 1, math.exp(0.01 * ((i * 7) % 5)), 1)
        for i in range(40)
    ]
    b = [Candle("yahoo", "NQ=F", Timeframe.M1, c.ts, 1, 1, 1, c.close * 2, 1) for c in a]
    inv = [Candle("yahoo", "INV", Timeframe.M1, c.ts, 1, 1, 1, 1 / c.close, 1) for c in a]
    db.upsert_candles(pg_conn, a + b + inv)
    rows = pg_conn.execute(
        "SELECT corr FROM trbot_rolling_corr('WIN$', 'NQ=F', 'M1', %s, %s, 10)", (T0, T0 + timedelta(hours=1))
    ).fetchall()
    assert len(rows) == 39 - 9 and all(abs(r[0] - 1) < 1e-9 for r in rows)
    rows = pg_conn.execute(
        "SELECT corr FROM trbot_rolling_corr('WIN$', 'INV', 'M1', %s, %s, 10)", (T0, T0 + timedelta(hours=1))
    ).fetchall()
    assert all(abs(r[0] + 1) < 1e-9 for r in rows)
    pg_conn.commit()
