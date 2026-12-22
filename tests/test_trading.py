import threading
from http.server import HTTPServer
from types import SimpleNamespace

import bridge
import httpx
import pytest

from trader import orders
from trader.bridge_client import BridgeClient, OrderError

EXP = 4102444800  # 2100


class TradingMt5:
    """MT5 em memória, conta netting, com os comportamentos que importam para ordens."""

    SYMBOL_TRADE_MODE_FULL = 4
    ORDER_FILLING_FOK, ORDER_FILLING_IOC, ORDER_FILLING_RETURN = 0, 1, 2
    TRADE_ACTION_DEAL, TRADE_ACTION_SLTP = 1, 6
    ORDER_TYPE_BUY, ORDER_TYPE_SELL = 0, 1
    POSITION_TYPE_BUY = DEAL_TYPE_BUY = DEAL_ENTRY_IN = 0
    ORDER_TIME_DAY = 1

    def __init__(self):
        self.trade_mode, self.login = 0, 123
        self.algo, self.api_disabled = True, False
        self.accepted_filling = self.ORDER_FILLING_IOC
        self.send_retcode = 10009
        self.drop_sl = self.reject_sltp = self.none_on_send = False
        self.pos, self.hist, self.sent = [], [], []
        self.symbols = [
            SimpleNamespace(name="WIN$", trade_mode=4, expiration_time=0),
            SimpleNamespace(name="WINJ27", trade_mode=4, expiration_time=EXP + 90),
            SimpleNamespace(name="WING27", trade_mode=4, expiration_time=EXP),
            SimpleNamespace(name="WINZ26", trade_mode=4, expiration_time=1000),
            SimpleNamespace(name="WINM27", trade_mode=0, expiration_time=EXP - 90),
        ]

    def initialize(self, **kw):
        return True

    def shutdown(self):
        pass

    def last_error(self):
        return (0, "x")

    def terminal_info(self):
        return SimpleNamespace(connected=True, trade_allowed=self.algo, tradeapi_disabled=self.api_disabled)

    def account_info(self):
        return SimpleNamespace(server="S", login=self.login, trade_mode=self.trade_mode, balance=1000.0, equity=1000.0)

    def symbols_get(self, group):
        return self.symbols

    def symbol_select(self, s, on):
        return True

    def symbol_info(self, s):
        return SimpleNamespace(trade_tick_size=5.0)

    def symbol_info_tick(self, s):
        return SimpleNamespace(bid=130000.0, ask=130005.0)

    def positions_get(self):
        return tuple(self.pos)

    def history_deals_get(self, a, b):
        return tuple(self.hist)

    def order_check(self, req):
        ok = req["type_filling"] == self.accepted_filling
        return SimpleNamespace(retcode=0 if ok else 10030, comment="")

    def order_send(self, req):
        self.sent.append(dict(req))
        if req["action"] == self.TRADE_ACTION_SLTP:
            if not self.reject_sltp:
                self.pos[0].sl = req["sl"]
            return SimpleNamespace(retcode=10009, comment="")
        if self.none_on_send:
            return None
        if self.send_retcode != 10009:
            return SimpleNamespace(retcode=self.send_retcode, comment="no")
        t = len(self.hist) + 1
        closing = "position" in req
        pid = req["position"] if closing else 900 + t
        if closing:
            self.pos = [p for p in self.pos if p.ticket != pid]
        else:
            self.pos.append(
                SimpleNamespace(
                    ticket=pid,
                    symbol=req["symbol"],
                    type=req["type"],
                    volume=req["volume"],
                    price_open=req["price"],
                    price_current=req["price"],
                    sl=0.0 if self.drop_sl else req["sl"],
                    tp=req["tp"],
                    profit=0.0,
                    magic=req["magic"],
                )
            )
        self.hist.append(
            SimpleNamespace(
                ticket=t,
                position_id=pid,
                time=1_800_000_000 - 3 * 3600,
                symbol=req["symbol"],
                type=req["type"],
                entry=1 if closing else 0,
                volume=req["volume"],
                price=req["price"],
                profit=-1.0 if closing else 0.0,
                commission=0.0,
                swap=0.0,
                fee=0.0,
                magic=0 if closing else req["magic"],
            )
        )
        return SimpleNamespace(retcode=10009, comment="")


@pytest.fixture
def mt5():
    return TradingMt5()


@pytest.fixture
def client(mt5):
    c = bridge.Mt5Client(mt5, -3, login="123", kill_terminals=lambda: None)
    c.poll_s = 0
    assert c.connect()
    return c


def buy(c, order_id="a", **kw):
    return c.open_market(**{"order_id": order_id, "root": "WIN", "side": "buy", "volume": 1, "sl": 502, "tp": 0, **kw})


def test_opens_nearest_tradable_contract_with_stop_then_closes(client, mt5):
    p = buy(client, tp=1000)
    assert (p["symbol"], p["side"], p["price_open"]) == ("WING27", "buy", 130005.0)
    assert p["sl"] == 129505.0 and p["tp"] == 131005.0  # arredondados ao passo de 5
    assert mt5.sent[0]["type_filling"] == mt5.ORDER_FILLING_IOC
    assert client.close("WDO") == []
    assert client.close("WIN") == [p["ticket"]]
    assert client.positions() == []
    # a saída veio sem magic e mesmo assim entra, com horário em UTC
    deals = client.deals(orders.datetime.now(orders.UTC), orders.datetime.now(orders.UTC))
    assert [d["entry"] for d in deals] == ["in", "out"]
    assert deals[0]["time"] == 1_800_000_000


def test_sell_stop_is_above_price(client):
    p = buy(client, side="sell", tp=1000)
    assert p["price_open"] == 130000.0 and p["sl"] > 130000 > p["tp"]


@pytest.mark.parametrize(
    "change, text",
    [
        ({"trade_mode": 2}, "não é demo"),
        ({"trade_mode": 1}, "não é demo"),
        ({"login": 999}, "diferente"),
        ({"algo": False}, "Algo Trading"),
        ({"api_disabled": True}, "Python"),
    ],
)
def test_refuses_without_sending(client, mt5, change, text):
    for k, v in change.items():
        setattr(mt5, k, v)
    with pytest.raises(bridge.BridgeError, match=text):
        buy(client)
    assert mt5.sent == []


def test_close_refused_on_real_account(client, mt5):
    buy(client)
    mt5.trade_mode = 2
    with pytest.raises(bridge.BridgeError, match="não é demo"):
        client.close(None)
    assert len(mt5.sent) == 1


def test_never_stacks_or_repeats(client, mt5):
    buy(client)
    with pytest.raises(bridge.BridgeError, match="já existe posição"):
        buy(client, "b")
    client.close(None)
    with pytest.raises(bridge.BridgeError, match="já foi enviada"):
        buy(client, "a")
    assert len(mt5.sent) == 2


def test_manual_position_blocks_open_and_is_never_closed(client, mt5):
    mt5.pos.append(SimpleNamespace(symbol="WING27", magic=0, ticket=5))
    with pytest.raises(bridge.BridgeError, match="já existe posição"):
        buy(client)
    assert client.close(None) == [] and mt5.sent == []


def test_no_answer_is_sent_only_once(client, mt5):
    mt5.none_on_send = True
    with pytest.raises(bridge.BridgeError, match="SEM RESPOSTA") as e:
        buy(client)
    assert e.value.status == 502 and len(mt5.sent) == 1


def test_market_closed_is_explained(client, mt5):
    mt5.send_retcode = 10018
    with pytest.raises(bridge.BridgeError, match="mercado fechado"):
        buy(client)


def test_missing_stop_is_added_or_position_closed(client, mt5):
    mt5.drop_sl = True
    assert buy(client)["sl"] == 129505.0
    client.close(None)
    mt5.reject_sltp = True
    with pytest.raises(bridge.BridgeError, match="fechei a posição"):
        buy(client, "b")
    assert mt5.pos == []


def test_move_stop_only_tightens(client, mt5):
    p = buy(client)
    sent = len(mt5.sent)
    assert client.move_stop(p["ticket"], 129400) == {"closed": False, "sl": 129505.0}  # mais longe: ignora
    assert len(mt5.sent) == sent
    assert client.move_stop(p["ticket"], 129902) == {"closed": False, "sl": 129900.0}
    assert mt5.pos[0].sl == 129900.0
    mt5.trade_mode = 2
    with pytest.raises(bridge.BridgeError, match="não é demo"):
        client.move_stop(p["ticket"], 129950)
    mt5.trade_mode = 0
    assert client.move_stop(p["ticket"], 130100)["closed"]  # o preço já passou do novo stop
    assert mt5.pos == []
    with pytest.raises(bridge.BridgeError, match="não encontrada"):
        client.move_stop(p["ticket"], 130100)


def test_move_stop_over_http(serve):
    b = BridgeClient(serve(bridge.FakeClient()), "tok")
    assert b.health()["move_stop"]
    pos = b.order("a", "WIN", "buy", 1, 100)
    b.move_stop(pos["ticket"], 130000)
    assert b.positions()[0]["sl"] == 130000
    for ticket, sl in ((None, 1), (pos["ticket"], 0), (pos["ticket"], "x"), (True, 1)):
        with pytest.raises(OrderError, match="inválido"):
            b.move_stop(ticket, sl)


@pytest.fixture
def serve():
    servers = []

    def start(client, token="tok"):
        srv = HTTPServer(("127.0.0.1", 0), bridge.make_handler(client, token))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return f"http://127.0.0.1:{srv.server_address[1]}"

    yield start
    for s in servers:
        s.shutdown()


def test_http_order_validation(serve):
    url = serve(bridge.FakeClient())
    ok = {"id": "a", "root": "WIN", "side": "buy", "volume": 1, "sl": 100}
    h = {"X-Bridge-Token": "tok"}
    assert httpx.post(url + "/order", json=ok).status_code == 401
    bad = [{"root": "PETR4"}, {"side": "x"}, {"volume": 2}, {"volume": 0.5}, {"sl": 0}, {"sl": "nan"}, {"id": ""}]
    for change in bad:
        assert httpx.post(url + "/order", json=ok | change, headers=h).status_code == 400, change
    assert httpx.post(url + "/order", content=b"[1]", headers=h).status_code == 400
    assert httpx.post(url + "/order", json=ok, headers=h).status_code == 200
    # sem token configurado, leitura funciona mas ordem nunca
    assert httpx.post(serve(bridge.FakeClient(), None) + "/order", json=ok).status_code == 401


@pytest.fixture
def no_db(monkeypatch):
    log = []
    monkeypatch.setattr(orders.store, "record_order", lambda conn, *a: log.append("enviando"))
    monkeypatch.setattr(orders.store, "finish_order", lambda conn, oid, status, *a, **k: log.append(status))
    monkeypatch.setattr(orders.store, "upsert_deals", lambda conn, deals: None)
    return log


def test_test_trade_end_to_end(serve, no_db):
    b = BridgeClient(serve(bridge.FakeClient()), "tok")
    said = []
    assert orders.run_test_trade(None, b, "WIN", "buy", 0, said.append)
    assert "FUNCIONOU" in said[-1] and "R$ -1,00" in said[-1]
    assert no_db == ["enviando", "executada"] and b.positions() == []


def test_test_trade_refused_and_uncertain(serve, no_db, client, mt5):
    b = BridgeClient(serve(client), "tok")
    mt5.send_retcode = 10018
    said = []
    assert not orders.run_test_trade(None, b, "WIN", "buy", 0, said.append)
    assert "mercado fechado" in said[-1]
    mt5.none_on_send = True
    assert not orders.run_test_trade(None, b, "WIN", "buy", 0, said.append)
    assert "trader fechar" in said[-1]
    assert no_db == ["enviando", "recusada", "enviando", "incerta"]


def test_old_bridge_is_explained():
    transport = httpx.MockTransport(lambda r: httpx.Response(501, text="<html>Unsupported method</html>"))
    b = BridgeClient("", "", httpx.Client(transport=transport, base_url="http://x"))
    with pytest.raises(OrderError, match="update.ps1"):
        b.close()


@pytest.mark.integration
def test_orders_and_deals_are_recorded(serve, pg_conn):
    b = BridgeClient(serve(bridge.FakeClient()), "tok")
    assert orders.run_test_trade(pg_conn, b, "WDO", "sell", 0, lambda s: None)
    assert pg_conn.execute("SELECT strategy, root, side, status FROM bot_orders").fetchall() == [
        ("teste", "WDO", "sell", "executada")
    ]
    orders.sync_deals(pg_conn, b)  # repetir não duplica
    assert pg_conn.execute("SELECT count(*), sum(profit) FROM bot_deals").fetchone() == (2, -1.0)
