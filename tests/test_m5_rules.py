"""Regras do M5 para todas as estratégias: filtro de tendência e stop móvel de distância fixa."""

from datetime import timedelta

import pytest

from trader import backtest, engine
from trader.market import M5, Bar, Market
from trader.strategies import (
    GRID,
    RULES,
    TRAIL_DISTANCE,
    TRAIL_TRIGGER,
    Params,
    Signal,
    apply_rules,
    base_name,
    evaluate,
    explain_volume_breakout,
    same_params_as,
    trend,
)

from .test_strategies import OPEN, FakeBridge, bars
from .test_volume_breakout import P, decisions, live, scene  # noqa: F401

BUY, SELL = Signal("buy", 500, 1000), Signal("sell", 500, 1000)


def market(closes):
    day = bars(closes)
    return Market("WIN", [day], {}), day, len(day) - 1


def test_trend_follows_the_two_averages():
    up = [130000 + 10 * k for k in range(70)]
    assert trend(*market(up)) == "alta"
    assert trend(*market([260000 - c for c in up])) == "baixa"
    assert trend(*market([130000] * 70)) == "neutra"
    assert trend(*market([*up, 130100])) == "neutra"  # médias em alta, preço abaixo da de 50
    assert trend(*market(up[:59])) == "neutra"  # menos de 60 candles


def test_trend_matches_the_reference_formula():
    pd = pytest.importorskip("pandas")
    closes = [130000 + (k * 7919 % 400) - 3 * k for k in range(140)]
    yesterday = [Bar(b.ts - timedelta(days=1), b.open, b.high, b.low, b.close) for b in bars(closes[:80])]
    today = bars(closes[80:])
    m = Market("WIN", [yesterday, today], {})
    for i in range(60):
        s = pd.Series(closes[: 81 + i][-100:])
        fast, slow = (s.ewm(span=n, adjust=False).mean().iloc[-1] for n in (21, 50))
        last = s.iloc[-1]
        want = "alta" if last > slow and fast > slow else "baixa" if last < slow and fast < slow else "neutra"
        assert trend(m, today, i) == want


def test_only_trades_with_the_trend():
    up, down = (market([130000 + s * 10 * k for k in range(70)]) for s in (1, -1))
    want = {"trail": 250, "trigger": 300}
    assert apply_rules(*up, BUY)[0] == Signal("buy", 500, 1000, **want)
    assert apply_rules(*down, SELL)[0] == Signal("sell", 500, 1000, **want)
    assert apply_rules(*up, SELL) == (None, "tendência alta no M5: não vende")
    assert apply_rules(*down, BUY) == (None, "tendência baixa no M5: não compra")
    flat = market([130000] * 70)
    assert apply_rules(*flat, BUY)[0] is None and apply_rules(*flat, SELL)[0] is None
    assert all(TRAIL_DISTANCE[r] <= TRAIL_TRIGGER[r] for r in TRAIL_TRIGGER)  # stop nunca pior que a entrada


@pytest.mark.parametrize("sign", [1, -1])
def test_simulated_stop_is_symmetric(sign):
    sig = Signal("buy" if sign > 0 else "sell", 500, 1000, trail=250, trigger=300)

    def run(*rows):
        """Linhas (abertura, a favor, contra, fechamento) em pontos a favor da entrada."""
        day = [Bar(OPEN, 9000, 9000, 9000, 9000)]
        for k, r in enumerate(rows):
            o, a, b, c = (9000 + sign * x for x in r)
            day.append(Bar(OPEN + (k + 1) * M5, o, max(a, b), min(a, b), c))
        t = backtest.simulate("WIN", day, 0, sig)
        return t.reason, sign * (t.exit - t.entry)

    assert run((0, 290, -10, 280), (280, 285, -100, -50)) == ("horario", -50)  # não chegou ao gatilho
    assert run((0, 300, -10, 290), (290, 295, 40, 60)) == ("stop móvel", 50)
    assert run((0, 600, -10, 590), (590, 600, 400, 420), (420, 430, 300, 310)) == ("stop móvel", 350)
    assert run((0, 400, -10, 100)) == ("stop móvel", 150)  # fechou além do stop novo
    assert run((0, 10, -10, 5), (5, 400, 0, 4)) == ("stop móvel", 150)  # candle contra: máxima antes da mínima
    assert run((0, 1000, -10, 990)) == ("alvo", 1000)
    assert run((0, 10, -500, -490)) == ("stop", -500)


def test_every_strategy_has_the_rules_version():
    assert {n for n in GRID if n.endswith(RULES)} == {
        n + RULES for n in GRID if not n.endswith(("_sr", "_movel", RULES))
    }
    assert same_params_as("bitcoin_15m_ema") == "bitcoin_15m" and base_name("bitcoin_15m_ema") == "bitcoin"
    assert same_params_as("bitcoin_15m") is None
    # a original compra fora da tendência; a versão com as regras, não
    m, today, i = scene()
    assert trend(m, today, i) == "neutra"
    p = Params(stop=0, reward=0, volume=1.5)
    assert evaluate("rompimento_volume", p, m, today, i) and not evaluate("rompimento_volume_ema", p, m, today, i)


def position(**kw):
    return {"ticket": 1, "symbol": "WING27", "side": "buy", "price_open": 130000.0, "sl": 129000.0, "profit": 0, **kw}


@pytest.mark.integration
def test_engine_trails_every_position(pg_conn):
    now = OPEN + timedelta(hours=2)
    wdo = {"symbol": "WDOF27", "side": "sell", "price_open": 5500.0, "sl": 5520.0}
    for pos, moved in (
        (position(price_current=130295.0), []),
        (position(price_current=130300.0), [(1, 130050.0)]),
        (position(price_current=130300.0, sl=130050.0), []),
        (position(price_current=130310.0, sl=130200.0), []),  # nunca recua
        (position(side="sell", sl=131000.0, price_current=129600.0), [(1, 129850.0)]),
        (position(**wdo, price_current=5494.5), []),
        (position(**wdo, price_current=5494.0), [(1, 5498.0)]),
    ):
        b = FakeBridge()
        b.open = [pos]
        # modo off: não abre nada, mas protege o que está aberto
        engine.Engine(pg_conn, b, "off", 300, m5_rules=True).step(now)
        assert b.moved == moved


@pytest.mark.integration
def test_engine_blocks_entries_against_the_trend(live, monkeypatch):  # noqa: F811
    conn, now = live
    b = FakeBridge()
    engine.Engine(conn, b, "rompimento_volume:WIN", 300, m5_rules=True).step(now)
    assert b.open == [] and decisions(conn) == [(False, "tendência neutra no M5: não compra")]
    monkeypatch.setattr("trader.strategies.trend", lambda *a: "alta")
    conn.execute("TRUNCATE bot_decisions")
    engine.Engine(conn, b, "rompimento_volume:WIN", 300, m5_rules=True).step(now)
    assert decisions(conn) == [(True, "ordem executada")]
    sl = explain_volume_breakout(*scene(), P).signal.sl
    assert conn.execute("SELECT sl_points, trail_points FROM bot_orders").fetchone() == (sl, 250)
