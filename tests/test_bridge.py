import json
import threading
from datetime import UTC, datetime, timedelta
from http.server import HTTPServer
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import bridge
import numpy as np
import pytest


class FakeMt5:
    TIMEFRAME_M1 = 1

    def __init__(self):
        self.requested = None

    def initialize(self, **kw):
        self.kw = kw
        return not self.fail_init

    def terminal_info(self):
        return SimpleNamespace(connected=True)

    def account_info(self):
        return SimpleNamespace(server="Demo", login=123, trade_mode=0)

    def symbol_select(self, symbol, enable):
        return symbol == "WIN$"

    fail_init = False

    def last_error(self):
        return (-6, "Terminal: Authorization failed") if self.fail_init else (0, "ok")

    def shutdown(self):
        pass

    def copy_rates_range(self, symbol, tf, start, end):
        self.requested = (start, end)
        dtype = [
            ("time", "i8"),
            ("open", "f8"),
            ("high", "f8"),
            ("low", "f8"),
            ("close", "f8"),
            ("tick_volume", "i8"),
            ("spread", "i4"),
            ("real_volume", "i8"),
        ]
        # horário do servidor (Brasília): 09:00 de 14/12/2026 "como se fosse UTC"
        t = int(datetime(2026, 12, 14, 9, 0, tzinfo=UTC).timestamp())
        return np.array([(t, 1, 2, 0.5, 1.5, 10, 1, 100)], dtype=dtype)


def test_mt5_client_converts_server_time_to_utc():
    mt5 = FakeMt5()
    c = bridge.Mt5Client(mt5, utc_offset_hours=-3, login="123", password="x", server="Demo")
    start = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
    rates = c.rates("WIN$", "M1", start, start + timedelta(hours=1))
    # pedido convertido para o relógio do servidor
    assert mt5.requested[0] == datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    assert mt5.kw["login"] == 123
    # resposta convertida de volta para UTC: 09:00 BRT = 12:00 UTC
    assert datetime.fromtimestamp(rates[0]["time"], UTC) == start
    assert rates[0]["real_volume"] == 100
    with pytest.raises(bridge.BridgeError):
        c.rates("XXX", "M1", start, start + timedelta(hours=1))


@pytest.fixture
def server():
    srv = HTTPServer(("127.0.0.1", 0), bridge.make_handler(bridge.FakeClient(), "tok"))
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def _get(url, token=None):
    req = Request(url, headers={"X-Bridge-Token": token} if token else {})
    with urlopen(req) as r:
        return r.status, json.loads(r.read())


def test_http_api(server):
    assert _get(server + "/health")[1]["ok"] is True
    with pytest.raises(HTTPError) as e:
        _get(server + "/rates?symbol=WIN$&timeframe=M1&start=2026-12-14T12:00:00Z&end=2026-12-14T13:00:00Z")
    assert e.value.code == 401
    status, body = _get(
        server + "/rates?symbol=WIN$&timeframe=M1&start=2026-12-14T12:00:00Z&end=2026-12-14T13:00:00Z", "tok"
    )
    assert status == 200 and len(body["rates"]) == 60
    with pytest.raises(HTTPError) as e:
        _get(server + "/rates?symbol=WIN$&timeframe=M1&start=2026-01-01T00:00:00Z&end=2026-03-01T00:00:00Z", "tok")
    assert e.value.code == 400


def test_init_failure_reports_code_and_hint():
    mt5 = FakeMt5()
    mt5.fail_init = True
    c = bridge.Mt5Client(mt5, utc_offset_hours=-3, login="123", password="x", server="XP-DEMO")
    h = c.health()
    assert h["ok"] is False
    assert "-6" in h["error"] and "XP-DEMO" in h["error"] and "senha" in h["error"]
    assert mt5.kw["timeout"] == 180000
