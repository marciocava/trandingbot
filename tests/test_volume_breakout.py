"""Rompimento de topo/fundo de 20 candles com volume, stop móvel e registro de decisões."""

from datetime import timedelta

import pytest
from psycopg.types.json import Jsonb

from trader import backtest, engine, orders
from trader.market import H1, M5, Bar, Market, Series
from trader.strategies import GRID_VERSION, Params, Signal, evaluate, explain_volume_breakout, trailing_offset

from .test_strategies import OPEN, FakeBridge

P = Params(stop=0, reward=0, volume=1.5)
YESTERDAY = OPEN - timedelta(days=1)


def flat(start, n, price=130000.0):
    return [Bar(start + k * M5, price, price + 50, price - 50, price, 1000.0) for k in range(n)]


def scene(last=(130000, 130310, 129990, 130300), volume=1600.0, at=6, root="WIN", nasdaq=None, dxy=None, events=()):
    """Ontem parado, hoje parado até o candle `at`, que é o dado em `last`."""
    today = flat(OPEN, at) + [Bar(OPEN + at * M5, *map(float, last), volume)]
    m = Market(root, [flat(YESTERDAY, 30), today], {}, list(events))
    hours = [OPEN + (k - 100) * H1 for k in range(101)]
    now = today[-1].end
    for sym, move in (("NQ=F", nasdaq), ("DX-Y.NYB", dxy)):
        if move is not None:
            s = Series(3 * M5, hours, [100.0 + k % 2 * 0.1 for k in range(101)], H1)
            k = sum(t + H1 + s.delay <= now for t in hours) - 1
            s.close[k] = s.close[k - 1] + move
            m.external_h1[sym] = s
    return m, today, at


def reason(m, today, i, p=P):
    v = explain_volume_breakout(m, today, i, p)
    assert (v.signal if v else None) == evaluate("rompimento_volume", p, m, today, i)
    return v and v.reason


def test_enters_with_volume_and_uses_yesterday_for_the_channel():
    v = explain_volume_breakout(*scene(at=3), P)  # 9h20: só 3 candles hoje
    assert (v.side, v.reason, v.volume_ratio) == ("buy", "entrada", 1.6)
    assert v.signal == Signal("buy", 310, 0, trail=310)  # stop na mínima do candle
    atr = explain_volume_breakout(*scene(), Params(stop=1.5, reward=0, volume=1.5))
    assert atr.signal.sl == 200  # 1,5 x 100 pontos sobe para o stop mínimo
    assert explain_volume_breakout(*scene(last=(130000, 130010, 129690, 129700)), P).side == "sell"
    m, today, i = scene(at=3)
    assert explain_volume_breakout(Market("WIN", [today], {}), today, i, P) is None  # sem 20 candles


def test_margin_or_strong_candle():
    # topo 130050, folga 20: fechou 10 acima
    assert reason(*scene(last=(130000, 130065, 129995, 130060))) == "entrada"  # candle de força
    assert reason(*scene(last=(130000, 130200, 129900, 130060))) is None  # pavio grande, sem folga
    assert reason(*scene(last=(130000, 130300, 129900, 130075))) == "entrada"  # passou da folga
    assert reason(*scene(last=(130000, 130300, 129900, 130040))) is None  # só tocou


def test_refusals_say_why():
    assert reason(*scene(volume=1400)) == "volume baixo (mínimo 1.5x)"
    assert reason(*scene(at=2)) == "entrada"  # fecha 9h15
    assert reason(*scene(at=1)) == "horário bloqueado"  # fecha 9h10
    assert reason(*scene(at=32)) == "entrada"  # 11h45
    assert reason(*scene(at=33)) == reason(*scene(at=58)) == "horário bloqueado"  # 11h50 e 13h55
    assert reason(*scene(at=59)) == reason(*scene(at=89)) == "entrada"  # 14h e 16h30
    assert reason(*scene(at=90)) == "horário bloqueado"
    assert reason(*scene(events=[OPEN + timedelta(minutes=45)])) == "evento de alto impacto"


def test_divergence_asks_for_double_volume():
    assert reason(*scene(nasdaq=1.0)) == "entrada"
    assert reason(*scene(nasdaq=-1.0)) == "Nasdaq contra: exige volume de 2x"
    assert reason(*scene(nasdaq=-1.0, volume=2100)) == "entrada"
    assert reason(*scene(nasdaq=-1.0, dxy=1.0)) == "Nasdaq e DXY contra: exige volume de 2x"
    wdo = {"root": "WDO", "last": (130000, 130310, 129990, 130300)}
    assert reason(*scene(**wdo, dxy=1.0, nasdaq=-1.0)) == "entrada"
    assert reason(*scene(**wdo, dxy=-1.0)) == "DXY contra: exige volume de 2x"
    # sem dado de fora não bloqueia
    assert "Nasdaq sem dado" in explain_volume_breakout(*scene(), P).macro


def test_trailing_offset():
    def path(*prices):
        return [Bar(OPEN + k * M5, 1000, p + 10, p - 10, p) for k, p in enumerate(prices)]

    assert trailing_offset("buy", 200, path(1000, 1180)) is None
    assert trailing_offset("buy", 200, path(1000, 1190)) == 0  # 1:1: stop na entrada
    assert trailing_offset("buy", 200, path(1000, 1490, 1300)) == 300  # nunca recua
    assert trailing_offset("sell", 200, path(1000, 690)) == 120
    assert trailing_offset("buy", 200, []) is None


def test_simulated_trail():
    def bar(k, o, h, low, c):
        return Bar(OPEN + k * M5, o, h, low, c)

    sig = Signal("buy", 200, 0, trail=200)
    day = [bar(0, 0, 0, 0, 0), bar(1, 1000, 1050, 950, 1000), bar(2, 1000, 1500, 990, 1480)]
    # o mesmo candle que faz a máxima não aciona o stop novo; o seguinte aciona
    t = backtest.simulate("WIN", [*day, bar(3, 1480, 1490, 1290, 1295)], 0, sig)
    assert (t.exit, t.reason, t.result) == (1300, "stop móvel", 57.5)
    t = backtest.simulate("WIN", [*day, bar(3, 1200, 1210, 1190, 1200)], 0, sig)
    assert t.exit == 1200  # abriu além do stop
    t = backtest.simulate("WIN", [*day[:2], bar(2, 1000, 1100, 700, 800)], 0, sig)
    assert (t.exit, t.reason) == (800, "stop")
    t = backtest.simulate("WIN", [day[0], day[1], bar(2, 1000, 1010, 600, 700)], 0, Signal("sell", 200, 0, trail=200))
    assert (t.exit, t.reason) == (700, "horario")  # sem alvo: tp=0 não encerra


def _insert(conn, some):
    for b in some:
        conn.execute(
            "INSERT INTO candles (ts, source, symbol, timeframe, open, high, low, close, volume)"
            " VALUES (%s, 'mt5', 'WIN$', 'M5', %s, %s, %s, %s, %s)",
            (b.ts, b.open, b.high, b.low, b.close, b.volume),
        )
    conn.commit()


@pytest.fixture
def live(pg_conn, monkeypatch):
    m, today, i = scene()
    _insert(pg_conn, m.days[0] + today)
    now = today[i].end + timedelta(seconds=70)
    real = orders.store.record_order

    def record(conn, *a):
        real(conn, *a)
        conn.execute("UPDATE bot_orders SET ts = %s", (now,))
        conn.commit()

    monkeypatch.setattr(orders.store, "record_order", record)
    pg_conn.execute(
        "INSERT INTO bot_backtests (strategy, root, trades, wins, result, recent_result, max_drawdown, approved,"
        " params, grid_version) VALUES ('rompimento_volume', 'WIN', 1, 1, 1, 1, 1, false, %s, %s)",
        (Jsonb(P.to_dict()), GRID_VERSION),
    )
    pg_conn.commit()
    return pg_conn, now


def decisions(conn):
    return conn.execute("SELECT accepted, reason FROM bot_decisions ORDER BY ts").fetchall()


@pytest.mark.integration
def test_engine_enters_logs_and_trails(live):
    conn, now = live
    b = FakeBridge()
    e = engine.Engine(conn, b, "rompimento_volume:WIN", 300)
    e.step(now)
    assert decisions(conn) == [(True, "ordem executada")]
    assert conn.execute("SELECT sl_points, tp_points, trail_points FROM bot_orders").fetchone() == (310, 0, 310)
    b.open = [{**b.open[0], "price_open": 131000.0, "sl": 130690.0}]  # contrato em outro patamar que o WIN$
    start = OPEN + 7 * M5
    _insert(conn, [Bar(start, 130300, 130500, 130250, 130450, 10)])
    e.step(now + M5)
    assert b.moved == []  # ainda não chegou a 1:1
    _insert(conn, [Bar(start + M5, 130450, 130710, 130400, 130700, 3000)])
    engine.set_paused(conn, True)
    e.step(now + 2 * M5)
    assert b.moved == [(1, 131100.0)]  # 410 a favor - 310, a partir do preço da posição
    b.open[0]["sl"] = 131100.0
    e.step(now + 2 * M5)
    assert len(b.moved) == 1
    engine.set_paused(conn, False)
    e.step(now + 2 * M5)
    assert decisions(conn)[-1] == (False, "já operou hoje")


@pytest.mark.integration
def test_engine_explains_open_position_old_bridge_and_refusal(live):
    conn, now = live

    def run(b):
        conn.execute("TRUNCATE bot_decisions, bot_orders")
        engine.Engine(conn, b, "todas", 300).step(now)
        return decisions(conn)[0]

    b = FakeBridge()
    b.can_move = False
    assert run(b) == (False, "ponte desatualizada: rode o update.ps1") and b.open == []
    b = FakeBridge()
    b.open = [{"ticket": 9, "symbol": "WING27", "side": "buy", "profit": 0.0}]
    assert run(b) == (False, "já havia posição aberta no ativo")
    b = FakeBridge()
    b.fail = "mercado fechado"
    assert run(b) == (False, "ordem não executada: mercado fechado")
