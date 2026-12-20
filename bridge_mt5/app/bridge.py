"""Ponte MT5: o único processo que fala com o terminal MetaTrader 5.

Roda com o Python *do Windows* (sob Wine no container, ou numa VPS Windows),
porque o pacote `MetaTrader5` só existe para Windows. Usa só a biblioteca padrão
além dele, para facilitar a instalação sob Wine.

Fase 1 (dados):
  GET /health                         estado do terminal e da conta
  GET /rates?symbol=WIN$&timeframe=M1&start=<ISO UTC>&end=<ISO UTC>
Ordens ficam para a Fase 4 e entram por Redis, nunca por aqui.

Variáveis de ambiente:
  MT5_LOGIN, MT5_PASSWORD, MT5_SERVER   conta (demo na Fase 1)
  MT5_PATH                              caminho do terminal64.exe (opcional)
  MT5_SERVER_UTC_OFFSET_HOURS           fuso do servidor da corretora (B3: -3)
  BRIDGE_TOKEN                          se definido, exigido no header X-Bridge-Token
  BRIDGE_HOST / BRIDGE_PORT             padrão 0.0.0.0:8765
  MT5_FAKE=1                            gera candles sintéticos, sem MT5 (desenvolvimento)
"""

import json
import logging
import math
import os
import random
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

log = logging.getLogger("bridge_mt5")

TIMEFRAMES = {"M1": 60, "M5": 300, "M15": 900, "H1": 3600, "D1": 86400}
MAX_RANGE = timedelta(days=31)


# Códigos de last_error() do pacote MetaTrader5 mais comuns no login
ERROR_HINTS = {
    -6: "login ou senha recusados; confira MT5_LOGIN/MT5_PASSWORD e se MT5_SERVER é o servidor DEMO certo",
    -10003: "terminal não encontrado no caminho MT5_PATH",
    -10004: "conexão do terminal com o servidor perdida",
    -10005: "tempo esgotado abrindo o terminal (MT5_INIT_TIMEOUT_MS); veja a tela via VNC",
}


class BridgeError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def parse_utc(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class Mt5Client:
    """Envolve o pacote MetaTrader5 e converte o horário do servidor para UTC.

    O MT5 devolve `time` como segundos no relógio do *servidor da corretora*
    (para a B3, horário de Brasília) e espera o período pedido nesse mesmo relógio.
    """

    def __init__(self, mt5_module, utc_offset_hours: float, login=None, password=None, server=None, path=None):
        self.mt5 = mt5_module
        self.offset = timedelta(hours=utc_offset_hours)
        self.login, self.password, self.server, self.path = login, password, server, path
        self.lock = threading.Lock()
        self._ready = False
        self.init_timeout_ms = int(os.environ.get("MT5_INIT_TIMEOUT_MS", "180000"))

    def ensure(self) -> None:
        if self._ready and self.mt5.terminal_info() is not None:
            return
        # Sob Wine o terminal demora para abrir na primeira vez; o padrão é 60 s.
        kwargs = {"timeout": self.init_timeout_ms}
        if self.path:
            kwargs["path"] = self.path
        if self.login:
            kwargs.update(login=int(self.login), password=self.password or "", server=self.server or "")
        if not self.mt5.initialize(**kwargs):
            code, msg = self.mt5.last_error()
            hint = ERROR_HINTS.get(code, "")
            self.mt5.shutdown()
            raise BridgeError(
                503,
                f"MT5 initialize falhou: código {code} ({msg}); servidor={self.server!r} login={self.login!r}"
                + (f". Dica: {hint}" if hint else ""),
            )
        self._ready = True

    def health(self) -> dict:
        with self.lock:
            try:
                self.ensure()
            except BridgeError as e:
                return {"ok": False, "error": str(e)}
            term = self.mt5.terminal_info()
            acc = self.mt5.account_info()
            return {
                "ok": bool(term and term.connected),
                "connected": bool(term and term.connected),
                "server": getattr(acc, "server", None),
                "login": getattr(acc, "login", None),
                "trade_mode": getattr(acc, "trade_mode", None),  # 0 = demo
            }

    def rates(self, symbol: str, timeframe: str, start: datetime, end: datetime) -> list[dict]:
        tf = getattr(self.mt5, f"TIMEFRAME_{timeframe}")
        with self.lock:
            self.ensure()
            if not self.mt5.symbol_select(symbol, True):
                raise BridgeError(404, f"símbolo não encontrado: {symbol}")
            # período em relógio do servidor, passado como datetime "UTC" ingênuo
            s = (start + self.offset).replace(tzinfo=UTC)
            e = (end + self.offset).replace(tzinfo=UTC)
            data = self.mt5.copy_rates_range(symbol, tf, s, e)
        if data is None:
            raise BridgeError(502, f"copy_rates_range falhou: {self.mt5.last_error()}")
        shift = int(self.offset.total_seconds())
        out = []
        for r in data:
            out.append(
                {
                    "time": int(r["time"]) - shift,
                    "open": float(r["open"]),
                    "high": float(r["high"]),
                    "low": float(r["low"]),
                    "close": float(r["close"]),
                    "tick_volume": int(r["tick_volume"]),
                    "real_volume": int(r["real_volume"]),
                    "spread": int(r["spread"]),
                }
            )
        return out


class FakeClient:
    """Passeio aleatório determinístico, para testar o pipeline sem corretora."""

    def health(self) -> dict:
        return {"ok": True, "connected": True, "server": "FAKE", "login": 0, "trade_mode": 0}

    def rates(self, symbol: str, timeframe: str, start: datetime, end: datetime) -> list[dict]:
        step = TIMEFRAMES[timeframe]
        base = 130000.0 if symbol.startswith("WIN") else 5500.0
        t = math.ceil(start.timestamp() / step) * step
        out = []
        while t < end.timestamp():
            local = datetime.fromtimestamp(t, UTC) - timedelta(hours=3)
            if local.weekday() < 5 and 9 <= local.hour < 18:
                rnd = random.Random(f"{symbol}:{timeframe}:{t}")
                o = base * (1 + 0.02 * math.sin(t / 86400))
                c = o * (1 + rnd.gauss(0, 0.0008))
                out.append(
                    {
                        "time": int(t),
                        "open": o,
                        "high": max(o, c) * 1.0003,
                        "low": min(o, c) * 0.9997,
                        "close": c,
                        "tick_volume": rnd.randint(50, 500),
                        "real_volume": rnd.randint(100, 5000),
                        "spread": 1,
                    }
                )
            t += step
        return out


def make_handler(client, token: str | None):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            log.info("%s %s", self.address_string(), fmt % args)

        def _send(self, status: int, body: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            try:
                url = urlparse(self.path)
                if url.path == "/health":
                    h = client.health()
                    return self._send(200 if h.get("ok") else 503, h)
                if token and self.headers.get("X-Bridge-Token") != token:
                    raise BridgeError(401, "token inválido")
                if url.path == "/rates":
                    q = {k: v[0] for k, v in parse_qs(url.query).items()}
                    for k in ("symbol", "timeframe", "start", "end"):
                        if k not in q:
                            raise BridgeError(400, f"parâmetro ausente: {k}")
                    if q["timeframe"] not in TIMEFRAMES:
                        raise BridgeError(400, f"timeframe inválido: {q['timeframe']}")
                    start, end = parse_utc(q["start"]), parse_utc(q["end"])
                    if end <= start or end - start > MAX_RANGE:
                        raise BridgeError(400, "período inválido (máximo 31 dias por pedido)")
                    rates = client.rates(q["symbol"], q["timeframe"], start, end)
                    return self._send(200, {"symbol": q["symbol"], "timeframe": q["timeframe"], "rates": rates})
                raise BridgeError(404, "rota não encontrada")
            except BridgeError as e:
                self._send(e.status, {"error": str(e)})
            except Exception as e:  # noqa: BLE001
                log.exception("erro na ponte")
                self._send(500, {"error": repr(e)})

    return Handler


def build_client():
    if os.environ.get("MT5_FAKE") == "1":
        return FakeClient()
    import MetaTrader5 as mt5  # noqa: N813  (só existe no Python do Windows)

    return Mt5Client(
        mt5,
        utc_offset_hours=float(os.environ.get("MT5_SERVER_UTC_OFFSET_HOURS", "-3")),
        login=os.environ.get("MT5_LOGIN") or None,
        password=os.environ.get("MT5_PASSWORD") or None,
        server=os.environ.get("MT5_SERVER") or None,
        path=os.environ.get("MT5_PATH") or None,
    )


def main() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(asctime)s %(levelname)s %(message)s")
    host = os.environ.get("BRIDGE_HOST", "0.0.0.0")
    port = int(os.environ.get("BRIDGE_PORT", "8765"))
    client = build_client()
    # O terminal pode demorar a abrir sob Wine; tenta conectar até dar certo.
    for attempt in range(1, 61):
        h = client.health()
        if h.get("ok"):
            log.info(
                "MT5 conectado: servidor=%s login=%s trade_mode=%s",
                h.get("server"),
                h.get("login"),
                h.get("trade_mode"),
            )
            break
        log.warning("MT5 ainda não pronto (tentativa %d): %s", attempt, h.get("error") or h)
        time.sleep(5)
    # HTTPServer de uma thread só: o pacote MetaTrader5 não é thread-safe.
    server = HTTPServer((host, port), make_handler(client, os.environ.get("BRIDGE_TOKEN") or None))
    log.info("ponte MT5 ouvindo em %s:%s", host, port)
    server.serve_forever()


if __name__ == "__main__":
    main()
