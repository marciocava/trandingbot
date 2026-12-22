"""Versões com stop móvel (_movel) e de 15 minutos (_15m)."""

from datetime import timedelta

import pytest
from psycopg.types.json import Jsonb

from trader import backtest, engine
from trader.market import M5, Bar, Market, Series, resample
from trader.strategies import GRID, GRID_VERSION, SLOW, TRAIL, Params, Signal, base_name, evaluate

from .test_strategies import OPEN, FakeBridge, bars

M15 = timedelta(minutes=15)


def rising_bitcoin(end):
    closes = [90000 + (k % 2) * 20 for k in range(97)] + [91000, 91500, 92000]
    return Series(M5, [end - 2 * M5 - (99 - k) * M5 for k in range(100)], closes)


def test_resample_is_aligned_and_complete():
    day = [Bar(OPEN + k * M5, k, k + 2, k - 2, k + 1, 10) for k in range(1, 8)]  # começa às 9h05
    out = resample(day, M15)
    assert [(b.ts, b.end) for b in out[:2]] == [(OPEN, OPEN + M15), (OPEN + M15, OPEN + 2 * M15)]
    assert (out[1].open, out[1].high, out[1].low, out[1].close, out[1].volume) == (3, 7, 1, 6, 30)


def test_trailing_version_only_changes_the_stop():
    day = bars([130000 + (k % 2) * 5 for k in range(20)])
    m = Market("WIN", [day], {"BTCUSDT": rising_bitcoin(day[15].end)})
    p = Params(stop=3, reward=1.5, threshold=1.5)
    plain, trail = (evaluate(n, p, m, day, 15) for n in ("bitcoin", "bitcoin" + TRAIL))
    assert plain.trail == 0 and trail == Signal(plain.side, plain.sl, plain.tp, trail=plain.sl)


def test_trailing_stop_and_target_in_the_simulation():
    sig = Signal("buy", 200, 600, trail=200)

    def run(*rows):
        day = [Bar(OPEN + k * M5, *r) for k, r in enumerate([(0, 0, 0, 0), *rows])]
        return backtest.simulate("WIN", day, 0, sig)

    up = (1000, 1350, 990, 1300)
    t = run(up, (1300, 1310, 1100, 1120))  # subiu 350, voltou: sai com 150 de ganho
    assert (t.reason, t.exit) == ("stop móvel", 1150)
    t = run(up, (1300, 1700, 1290, 1650))
    assert (t.reason, t.exit) == ("alvo", 1600)


def test_slow_version_decides_only_when_15_minutes_close():
    day = bars([130000 + (k % 2) * 5 for k in range(30)])
    p = Params(stop=3, reward=1.5, threshold=1.5)
    decided = []
    for i in range(12, 30):
        m = Market("WIN", [day], {"BTCUSDT": rising_bitcoin(day[i].end)})
        if evaluate("bitcoin" + SLOW, p, m, day, i):
            decided.append(i)
    # 14 é o M5 das 10h10, que fecha o candle de 15 min das 10h15
    assert decided == [14, 17, 20, 23, 26, 29]


def test_slow_volume_breakout_uses_15_minute_candles():
    """O candle de 5 min rompe, mas o de 15 fecha de volta no canal: não é sinal."""
    before = [Bar(OPEN + timedelta(days=-1) + k * M5, 130000, 130050, 129950, 130000, 1000) for k in range(90)]
    p = Params(stop=0, reward=0, volume=1.3)

    def today(last):
        first = [Bar(OPEN + k * M5, 130000, 130050, 129950, 130000, 1000) for k in range(3)]
        return first + [Bar(OPEN + (3 + k) * M5, *c, 2000) for k, c in enumerate(last)]

    spike, back = (130000, 130310, 129990, 130300), (130300, 130305, 129990, 130000)
    flat = (130000, 130040, 129990, 130000)
    day = today([spike, back, flat])
    m = Market("WIN", [before, day], {})
    assert evaluate("rompimento_volume", p, m, day, 3) is not None
    assert [evaluate("rompimento_volume" + SLOW, p, m, day, i) for i in range(6)] == [None] * 6
    day = today([flat, flat, spike])
    sig = evaluate("rompimento_volume" + SLOW, p, Market("WIN", [before, day], {}), day, 5)
    assert sig.side == "buy" and sig.trail == sig.sl


def test_versions_and_modes():
    assert {n for n in GRID if n.endswith((TRAIL, SLOW))} == {
        "bitcoin_movel",
        "mercados_fora_1h_movel",
        "bitcoin_15m",
        "mercados_fora_1h_15m",
        "rompimento_volume_15m",
    }
    assert {base_name(n) for n in GRID} == {n for n in GRID if base_name(n) == n}
    engine.parse_mode("bitcoin_movel:WIN,mercados_fora_1h_15m:WDO")
    with pytest.raises(ValueError, match="uma só versão"):
        engine.parse_mode("bitcoin_movel:WIN,bitcoin_15m:WIN")


@pytest.mark.integration
def test_one_version_per_strategy_in_the_automatic_modes(pg_conn):
    for name in ("bitcoin_15m", "bitcoin_movel", "mercados_fora_1h", "mercados_fora_1h_movel"):
        pg_conn.execute(
            "INSERT INTO bot_backtests (strategy, root, trades, wins, result, recent_result, max_drawdown, approved,"
            " params, grid_version) VALUES (%s, 'WIN', 1, 1, 1, 1, 1, true, %s, %s)",
            (name, Jsonb(Params(3, 1.5).to_dict()), GRID_VERSION),
        )
    for mode in ("aprovadas", "todas"):
        allowed = engine.Engine(pg_conn, FakeBridge(), mode, 300)._allowed("WIN")
        assert list(allowed) == ["mercados_fora_1h", "bitcoin_movel"]
