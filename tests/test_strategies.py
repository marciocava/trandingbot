from datetime import UTC, datetime, time, timedelta

import pytest

from trader import backtest, engine, orders
from trader.bridge_client import OrderError
from trader.market import BRT, M5, Bar, Market, Series, split_days
from trader.strategies import Signal, evaluate

OPEN = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)  # segunda, 9h em Brasília


def bars(closes, start=OPEN, spread=10.0):
    out, prev = [], closes[0]
    for k, c in enumerate(closes):
        out.append(Bar(start + k * M5, prev, max(prev, c) + spread, min(prev, c) - spread, c))
        prev = c
    return out


def mk(day, ext=None, events=(), root="WIN"):
    return Market(root, [day], ext or {}, list(events))


FLAT = [130000.0] * 6


def test_opening_breakout_only_on_the_crossing_bar():
    day = bars(FLAT + [130000, 130100, 130200])
    m = mk(day)
    assert [evaluate("rompimento", m, day, i) for i in (6, 8)] == [None, None]
    sig = evaluate("rompimento", m, day, 7)
    assert sig == Signal("buy", 200, 300)  # faixa de 20 pontos sobe para o stop mínimo
    down = bars(FLAT + [130000, 129900])
    assert evaluate("rompimento", mk(down), down, 7).side == "sell"


def test_no_entry_near_event_or_late():
    day = bars(FLAT + [130000, 130100])
    assert evaluate("rompimento", mk(day, events=[day[7].end + timedelta(minutes=10)]), day, 7) is None
    late = bars(FLAT * 14 + [130000] * 7)
    late[-1] = Bar(late[-1].ts, 1, 1, 1, 1)
    assert late[-1].end.astimezone(BRT).time() > time(16, 30)
    assert evaluate("rompimento", mk(late), late, len(late) - 1) is None


def test_external_series_hides_what_was_not_published():
    s = Series(timedelta(minutes=15), [OPEN + k * M5 for k in range(10)], list(range(10)))
    # às 9h50 só existe o que fechou até 9h35: candle aberto às 9h30 (índice 6)
    assert s.visible(OPEN + timedelta(minutes=50), 3) == [4, 5, 6]
    assert s.visible(OPEN + timedelta(hours=5), 3) is None  # parado


def test_signals_never_use_the_future():
    """Mudar tudo o que vem depois do instante da decisão não muda o sinal."""
    import random

    rnd = random.Random(1)

    def walk(n, p):
        out = []
        for _ in range(n):
            p *= 1 + rnd.gauss(0, 0.002)
            out.append(p)
        return out

    start = OPEN - 150 * M5
    ts = [start + k * M5 for k in range(250)]
    found = 0
    for _ in range(40):
        day = bars(walk(90, 130000.0))
        btc = walk(250, 90000.0)
        for i in range(12, 85):
            full = mk(day, {"BTCUSDT": Series(M5, ts, btc)})
            cut = sum(t + 2 * M5 <= day[i].end for t in ts)
            past = mk(day[: i + 1], {"BTCUSDT": Series(M5, ts[:cut], btc[:cut])})
            for name in ("bitcoin", "rompimento"):
                a = evaluate(name, full, day, i)
                assert a == evaluate(name, past, day[: i + 1], i)
                found += a is not None
    assert found > 20


def test_catch_up_direction_per_contract():
    closes = [90000 + (k % 2) * 20 for k in range(100)]
    closes[-3:] = [91000, 91500, 92000]
    day = bars([130000 + (k % 2) * 5 for k in range(20)])
    end = day[15].end
    s = Series(M5, [end - 2 * M5 - (99 - k) * M5 for k in range(100)], closes)
    assert evaluate("bitcoin", mk(day, {"BTCUSDT": s}), day, 15).side == "buy"
    assert evaluate("bitcoin", mk(day, {"BTCUSDT": s}, root="WDO"), day, 15).side == "sell"


def _bar(k, o, h, low, c):
    return Bar(OPEN + k * M5, o, h, low, c)


def test_simulate_exits_and_costs():
    sig = Signal("buy", 200, 300)
    first = _bar(0, 0, 0, 0, 0)
    entry = _bar(1, 1000, 1050, 950, 1000)
    # alvo: 300 pontos x 0,20 - 2,50
    t = backtest.simulate("WIN", [first, entry, _bar(2, 1000, 1400, 990, 1300)], 0, sig)
    assert (t.reason, t.result) == ("alvo", 57.5)
    # stop e alvo no mesmo candle: conta o stop
    t = backtest.simulate("WIN", [first, entry, _bar(2, 1000, 1400, 700, 1300)], 0, sig)
    assert (t.reason, t.result) == ("stop", -42.5)
    # abriu além do stop: perde mais que o stop
    t = backtest.simulate("WIN", [first, entry, _bar(2, 700, 720, 650, 700)], 0, sig)
    assert (t.exit, t.reason) == (700, "stop")
    # venda
    t = backtest.simulate("WIN", [first, entry, _bar(2, 1000, 1010, 600, 700)], 0, Signal("sell", 200, 300))
    assert t.result == 57.5
    # fecha às 17h45
    day = [_bar(k, 1000, 1010, 990, 1000) for k in range(112)]
    t = backtest.simulate("WIN", day, 0, sig)
    assert t.reason == "horario" and t.exit_ts.astimezone(BRT).time() == time(17, 45)


def test_summary_and_approval():
    def trades(rs):
        return [backtest.Trade(OPEN, OPEN, "buy", 1, 1, "alvo", r) for r in rs]

    s = backtest.summarize(trades([10, -5, -5, 10]))
    assert (s["result"], s["max_drawdown"], s["wins"], s["approved"]) == (10, 10, 2, False)  # poucas operações
    assert backtest.summarize(trades([20, -10] * 30))["approved"]
    # ganhou no passado, mas perde no terço recente
    assert not backtest.summarize(trades([50, -10] * 20 + [10, -20] * 10))["approved"]
    assert backtest.summarize([])["trades"] == 0


def test_split_days_uses_brasilia_date():
    b = bars([1.0, 1.0], start=datetime(2026, 12, 15, 2, 55, tzinfo=UTC))
    assert len(split_days(b)) == 2


class FakeBridge:
    def __init__(self):
        self.open, self.closed, self.fail = [], 0, None

    def positions(self):
        return self.open

    def order(self, order_id, root, side, volume, sl, tp=0):
        if self.fail:
            raise OrderError(self.fail)
        pos = {"ticket": 1, "symbol": root + "G27", "side": side, "price_open": 1.0, "profit": 0.0}
        self.open = [pos]
        return pos

    def close(self, root=None):
        self.closed += 1
        self.open = []
        return [1]


def _seed(conn, n):
    for b in bars(FLAT + [130000, 130100][: n - 6]):
        conn.execute(
            "INSERT INTO candles (ts, source, symbol, timeframe, open, high, low, close)"
            " VALUES (%s, 'mt5', 'WIN$', 'M5', %s, %s, %s, %s)",
            (b.ts, b.open, b.high, b.low, b.close),
        )
    conn.commit()


NOW = OPEN + 8 * M5 + timedelta(seconds=70)


@pytest.fixture
def seeded(pg_conn, monkeypatch):
    _seed(pg_conn, 8)
    # bot_orders.ts usa o relógio do banco; a regra "uma por dia" precisa do dia simulado
    real = orders.store.record_order

    def record(conn, *a):
        real(conn, *a)
        conn.execute("UPDATE bot_orders SET ts = %s", (NOW,))
        conn.commit()

    monkeypatch.setattr(orders.store, "record_order", record)
    return pg_conn


@pytest.mark.integration
def test_engine_trades_once_and_restart_does_not_repeat(seeded):
    b = FakeBridge()
    engine.Engine(seeded, b, "todas", 300).step(NOW)
    assert [p["symbol"] for p in b.open] == ["WING27"]
    row = seeded.execute("SELECT strategy, side, status FROM bot_orders").fetchall()
    assert row == [("rompimento", "buy", "executada")]
    b.open = []
    engine.Engine(seeded, b, "todas", 300).step(NOW)  # reiniciou no mesmo candle
    assert b.open == []


@pytest.mark.integration
def test_engine_modes_pause_and_stale_data(seeded):
    b = FakeBridge()
    engine.Engine(seeded, b, "off", 300).step(NOW)
    engine.Engine(seeded, b, "aprovadas", 300).step(NOW)  # nenhuma aprovada ainda
    engine.Engine(seeded, b, "todas", 300).step(NOW + timedelta(minutes=5))  # candle velho
    engine.set_paused(seeded, True)
    engine.Engine(seeded, b, "todas", 300).step(NOW)
    assert b.open == []
    engine.set_paused(seeded, False)
    seeded.execute(
        "INSERT INTO bot_backtests VALUES ('rompimento', 'WIN', now(), null, null, 50, 30, 1, 1, 2, 2, 1, true)"
    )
    engine.Engine(seeded, b, "aprovadas", 300).step(NOW)
    assert len(b.open) == 1


@pytest.mark.integration
def test_engine_daily_loss_and_end_of_day(seeded):
    b = FakeBridge()
    b.open = [{"symbol": "WDOF27", "profit": -120.0}]
    seeded.execute("INSERT INTO bot_deals VALUES (1, 1, %s, 'WING27', 'sell', 'out', 1, 1, -200, 0)", (OPEN,))
    e = engine.Engine(seeded, b, "todas", 300)
    e.step(NOW)
    assert b.closed == 1 and seeded.execute("SELECT count(*) FROM bot_orders").fetchone()[0] == 0
    b.open = [{"symbol": "WDOF27", "profit": 0.0}]
    e.step(datetime(2026, 12, 14, 20, 46, tzinfo=UTC))
    assert b.closed == 2


def test_engine_rejects_bad_settings():
    for mode, limit in (("ligado", 300), ("todas", 0)):
        with pytest.raises(ValueError):
            engine.Engine(None, None, mode, limit)


@pytest.mark.integration
def test_backtest_from_database(pg_conn):
    for d in range(3):
        for b in bars(FLAT + [130000, 130100] + [130100 + 40 * k for k in range(1, 100)], OPEN + timedelta(days=d)):
            pg_conn.execute(
                "INSERT INTO candles (ts, source, symbol, timeframe, open, high, low, close)"
                " VALUES (%s, 'mt5', 'WIN$', 'M5', %s, %s, %s, %s)",
                (b.ts, b.open, b.high, b.low, b.close),
            )
    # Bitcoin em M1: só o 5º minuto de cada bloco conta
    for k in range(10):
        pg_conn.execute(
            "INSERT INTO candles VALUES (%s, 'binance', 'BTCUSDT', 'M1', 1, 1, 1, %s)", (OPEN + timedelta(minutes=k), k)
        )
    now = datetime(2026, 12, 16, 15, 0, tzinfo=UTC)
    m = backtest.market.load(pg_conn, "WIN", OPEN, now)
    assert m.external["BTCUSDT"].close == [4, 9] and m.external["BTCUSDT"].ts == [OPEN, OPEN + M5]
    for _ in range(2):  # rodar de novo substitui
        rows = {(r["strategy"], r["root"]): r for r in backtest.run_all(pg_conn, now)}
    r = rows["rompimento", "WIN"]
    assert (r["trades"], r["wins"], r["result"]) == (2, 2, 115.0)  # hoje, pela metade, fica de fora
    assert pg_conn.execute("SELECT count(*) FROM bot_backtest_trades").fetchone()[0] == 2
