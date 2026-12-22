"""Alvo por suporte e resistência do H1 (versões _sr)."""

from datetime import UTC, datetime, timedelta

import pytest
from psycopg.types.json import Jsonb

from trader import backtest, engine, strategies
from trader.market import H1, M5, Bar, Market
from trader.strategies import GRID, GRID_VERSION, SR, Params, Signal, adjust_target, evaluate, price_levels

from .test_strategies import FLAT, NOW, OPEN, FakeBridge, bars
from .test_strategies import P as BASE
from .test_strategies import seeded as seeded  # noqa: PLC0414  (fixture)

SELL, BUY = Signal("sell", 500, 1000), Signal("buy", 500, 1000)


def hours(ranges, start=OPEN):
    """Um pregão com um candle de 1 hora (12 de M5) para cada (máxima, mínima)."""
    return [
        Bar(start + h * H1 + k * M5, low, high if k == 5 else low, low, low)
        for h, (high, low) in enumerate(ranges)
        for k in range(12)
    ]


# topo em 1300 e fundo em 700; as pontas não têm os dois vizinhos
DAY = hours([(1200, 900), (1300, 800), (1250, 700), (1240, 750), (1500, 760)])


def at(hour, day=DAY):
    return price_levels(Market("WIN", [day], {}), OPEN + hour * H1)


def test_levels_need_the_next_candle_closed():
    assert at(5) == ([1300], [700])
    assert at(3) == ([1300], [])  # o fundo da 3ª hora só se confirma quando a 4ª fecha
    assert at(4) == ([1300], [700])
    assert price_levels(Market("WIN", [DAY], {}), OPEN + 4 * H1 - timedelta(minutes=5)) == ([1300], [])


def test_equal_neighbour_is_not_a_level():
    assert at(3, hours([(1200, 900), (1300, 800), (1300, 800)])) == ([], [])


def test_only_the_last_60_candles_count():
    days = [hours([(1200, 900), (5000, 100), (1200, 900)])]
    for d in range(1, 11):
        days.append(hours([(1200, 900)] * 6, OPEN + timedelta(days=d)))
    m = Market("WIN", days, {})
    assert price_levels(m, days[9][-1].end) == ([5000], [100])  # 57 candles
    assert price_levels(m, days[10][-1].end) == ([], [])  # 63 candles


@pytest.fixture
def adjust(monkeypatch):
    def run(sig, price, levels, root="WIN"):
        monkeypatch.setattr(strategies, "price_levels", lambda *_: levels)
        return adjust_target(Market(root, [DAY], {}), price, OPEN, sig)[0]

    return run


def test_target_moves_to_just_before_the_nearest_level(adjust):
    assert adjust(SELL, 10000, ([10100], [9300, 9200])).tp == 700 - 60
    assert adjust(BUY, 10000, ([10900, 10800], [9900])).tp == 800 - 60
    assert adjust(Signal("sell", 10, 30), 5500, ([], [5480]), "WDO").tp == 18


def test_target_is_never_extended(adjust):
    assert adjust(SELL, 10000, ([], [8950])).tp == 990
    assert adjust(SELL, 10000, ([], [8940])) == SELL  # nível menos a folga cai no alvo original
    assert adjust(SELL, 10000, ([], [5000])) == SELL
    assert adjust(SELL, 10000, ([10100], [10050])) == SELL  # nada abaixo do preço


def test_too_close_level_discards_the_entry(adjust):
    assert adjust(SELL, 10000, ([], [9601])) is None  # 399 < 0,8 x 500
    assert adjust(SELL, 10000, ([], [9600])).tp == 340
    assert adjust(BUY, 10000, ([10100, 12000], [])) is None


def test_every_fixed_target_strategy_has_the_version():
    assert {n for n in GRID if n.endswith(SR)} == {n + SR for n in GRID if not n.endswith(SR)} - {
        "rompimento_volume" + SR
    }


def _history_with(level_high):
    """Ontem com uma resistência em `level_high`; hoje rompimento de compra a 130100."""
    yesterday = hours([(129990, 129000), (level_high, 129000), (129990, 129000), (129980, 129000)], OPEN - H1 * 24)
    today = bars(FLAT + [130000, 130100, 130100])
    return Market("WIN", [yesterday, today], {}), today


def test_strategy_and_simulation_use_the_adjusted_target():
    p = Params(stop=3, reward=3)  # stop 200, alvo 600
    m, day = _history_with(130400)
    assert evaluate("rompimento", p, m, day, 7) == Signal("buy", 200, 600)
    sig = evaluate("rompimento_sr", p, m, day, 7)
    assert sig == Signal("buy", 200, 240)
    after = [*day[:9], Bar(day[8].ts + M5, 130100, 130350, 130090, 130300)]
    assert backtest.simulate("WIN", after, 7, sig).reason == "alvo"
    m, day = _history_with(130250)
    assert evaluate("rompimento_sr", p, m, day, 7) is None


def test_comparison_uses_the_same_variation(monkeypatch):
    m, _ = _history_with(130400)
    monkeypatch.setattr(backtest, "run_strategy", lambda name, p, m: [])
    fixed = GRID["rompimento"][3]
    assert backtest.choose("rompimento_sr", m, fixed)[0] == fixed


def test_mode_refuses_both_versions_on_the_same_asset():
    assert engine.parse_mode("bitcoin_sr:WIN,bitcoin:WDO")
    with pytest.raises(ValueError, match="não as duas"):
        engine.parse_mode("bitcoin:WIN,bitcoin_sr:WIN")


def _enable(conn, resistance):
    conn.execute(
        "INSERT INTO bot_backtests (strategy, root, trades, wins, result, recent_result, max_drawdown, approved,"
        " params, grid_version) VALUES ('rompimento_sr', 'WIN', 1, 1, 1, 1, 1, false, %s, %s)",
        (Jsonb(BASE.to_dict()), GRID_VERSION),
    )
    for b in hours([(129990, 129000), (resistance, 129000), (129990, 129000)], OPEN - H1 * 24):
        conn.execute(
            "INSERT INTO candles (ts, source, symbol, timeframe, open, high, low, close)"
            " VALUES (%s, 'mt5', 'WIN$', 'M5', %s, %s, %s, %s)",
            (b.ts, b.open, b.high, b.low, b.close),
        )
    conn.commit()


@pytest.mark.integration
def test_engine_sends_adjusted_target_and_explains(seeded):
    _enable(seeded, 130300)  # alvo original 300: vira 200 - 60
    b = FakeBridge()
    engine.Engine(seeded, b, "rompimento_sr:WIN", 300).step(NOW)
    assert seeded.execute("SELECT strategy, tp_points FROM bot_orders").fetchall() == [("rompimento_sr", 140)]
    accepted, details = seeded.execute("SELECT accepted, macro FROM bot_decisions").fetchone()
    assert accepted and details == "resistência a 200 pontos, alvo de 300 para 140"
    # voltar para a original no mesmo dia não abre outra
    b.open = []
    engine.Engine(seeded, b, "rompimento:WIN", 300).step(NOW)
    assert b.open == []


@pytest.mark.integration
def test_engine_records_the_discarded_entry(seeded):
    _enable(seeded, 130200)
    b = FakeBridge()
    engine.Engine(seeded, b, "rompimento_sr:WIN", 300).step(NOW)
    assert b.open == []
    accepted, reason = seeded.execute("SELECT accepted, reason FROM bot_decisions").fetchone()
    assert not accepted and "resistência a 100 pontos" in reason


@pytest.mark.integration
def test_backtest_keeps_original_results_and_pairs_the_versions(pg_conn):
    now = datetime(2026, 12, 16, 15, 0, tzinfo=UTC)
    for name, p in ((r["strategy"], r["params"].obj) for r in backtest.run_all(pg_conn, now) if r["root"] == "WIN"):
        if name.endswith(SR):
            row = pg_conn.execute(
                "SELECT params FROM bot_backtests WHERE strategy = %s AND root = 'WIN'", (name.removesuffix(SR),)
            ).fetchone()
            assert row[0] == p
