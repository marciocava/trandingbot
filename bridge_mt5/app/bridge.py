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
    -10003: "o terminal abriu mas não respondeu (atualizando, travado num diálogo ou ainda carregando); "
    "a ponte fecha e tenta de novo sozinha",
    -10004: "conexão do terminal com o servidor perdida",
    -10005: "tempo esgotado abrindo o terminal (MT5_INIT_TIMEOUT_MS); veja a tela via VNC",
}


def kill_wine_terminals() -> None:
    """Fecha terminais MT5 que sobraram de tentativas anteriores (taskkill do Wine)."""
    import subprocess

    subprocess.run(["taskkill", "/F", "/IM", "terminal64.exe"], capture_output=True, timeout=30, check=False)
    time.sleep(2)


def launch_detached(cmd: list[str]) -> None:
    import subprocess

    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def write_startup_ini(path: str, login, password, server) -> None:
    """Arquivo de inicialização do MT5 (/config): loga direto, sem diálogos.
    Contém a senha: é apagado logo depois que o terminal conecta."""
    lines = ["[Common]"]
    if login:
        lines += [f"Login={login}", f"Password={password or ''}", f"Server={server or ''}"]
    lines += ["KeepPrivate=1", "NewsEnable=0", "[Experts]", "Enabled=1", "AllowDllImport=0", "AllowLiveTrading=0"]
    with open(path, "w", encoding="utf-16") as f:
        f.write("\r\n".join(lines) + "\r\n")


def connection_loop(client, stop: threading.Event, min_wait: float = 5, max_wait: float = 300, check_every=30):
    """Mantém o MT5 conectado, com espera crescente entre falhas (5 s até 5 min)."""
    wait = min_wait
    was_ok = False
    while not stop.is_set():
        if client.connect():
            if not was_ok:
                h = client.health()
                log.info(
                    "MT5 conectado: servidor=%s login=%s trade_mode=%s",
                    h.get("server"),
                    h.get("login"),
                    h.get("trade_mode"),
                )
            was_ok, wait = True, min_wait
            stop.wait(check_every)
        else:
            was_ok = False
            log.warning("MT5 não conectado; nova tentativa em %.0f s: %s", wait, client.last_error)
            stop.wait(wait)
            wait = min(wait * 2, max_wait)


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

    Só `connect()` chama `initialize()`, e só a thread de conexão chama `connect()`.
    Cada `initialize()` que falha pode deixar um terminal64.exe aberto sob Wine;
    por isso, antes de cada nova tentativa, os terminais que sobraram são fechados.
    `/health` e `/rates` nunca abrem terminal.
    """

    def __init__(
        self,
        mt5_module,
        utc_offset_hours: float,
        login=None,
        password=None,
        server=None,
        path=None,
        kill_terminals=None,
        launcher=None,
    ):
        self.mt5 = mt5_module
        self.offset = timedelta(hours=utc_offset_hours)
        self.login, self.password, self.server, self.path = login, password, server, path
        self.lock = threading.Lock()
        self._ready = False
        self.last_error: str | None = "ainda não conectou"
        self.init_timeout_ms = int(os.environ.get("MT5_INIT_TIMEOUT_MS", "180000"))
        self.kill_terminals = kill_terminals or kill_wine_terminals
        self.launcher = launcher
        self.startup_wait = float(os.environ.get("MT5_STARTUP_WAIT_S", "30"))
        self._ini: str | None = None

    def connect(self) -> bool:
        """Uma tentativa de abrir o terminal e logar. Devolve True se conectado."""
        with self.lock:
            if self._ready and self.mt5.terminal_info() is not None:
                return True
            self._ready = False
            self.mt5.shutdown()
            self.kill_terminals()
            self.launch_terminal()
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
                self.kill_terminals()
                self._remove_ini()
                self.last_error = (
                    f"MT5 initialize falhou: código {code} ({msg}); servidor={self.server!r} login={self.login!r}"
                    + (f". Dica: {hint}" if hint else "")
                )
                return False
            self._ready = True
            self.last_error = None
            self._remove_ini()
            return True

    def launch_terminal(self) -> None:
        """Abre o terminal com um /config que já faz o login, e espera ele subir.
        Sem isso, o initialize() abre o terminal sem login e pode ficar preso num
        diálogo que ninguém vê."""
        if not self.path or self.launcher is None:
            return
        ini = os.path.join(os.environ.get("TEMP", "C:\\windows\\temp"), "trbot-mt5-startup.ini")
        write_startup_ini(ini, self.login, self.password, self.server)
        self._ini = ini
        self.launcher([self.path, f"/config:{ini}"])
        time.sleep(self.startup_wait)

    def _remove_ini(self) -> None:
        if self._ini and os.path.exists(self._ini):
            os.remove(self._ini)
        self._ini = None

    def _require_ready(self) -> None:
        if not self._ready:
            raise BridgeError(503, self.last_error or "MT5 não conectado")

    def health(self) -> dict:
        if not self.lock.acquire(timeout=5):
            return {"ok": False, "error": "ponte ocupada (conectando ao MT5)"}
        try:
            if not self._ready or self.mt5.terminal_info() is None:
                self._ready = False
                return {"ok": False, "error": self.last_error or "MT5 não conectado"}
            term = self.mt5.terminal_info()
            acc = self.mt5.account_info()
            return {
                "ok": bool(term and term.connected),
                "connected": bool(term and term.connected),
                "server": getattr(acc, "server", None),
                "login": getattr(acc, "login", None),
                "trade_mode": getattr(acc, "trade_mode", None),  # 0 = demo
            }
        finally:
            self.lock.release()

    def rates(self, symbol: str, timeframe: str, start: datetime, end: datetime) -> list[dict]:
        tf = getattr(self.mt5, f"TIMEFRAME_{timeframe}")
        if not self.lock.acquire(timeout=30):
            raise BridgeError(503, "ponte ocupada (conectando ao MT5)")
        try:
            self._require_ready()
            if not self.mt5.symbol_select(symbol, True):
                raise BridgeError(404, f"símbolo não encontrado: {symbol}")
            # período em relógio do servidor, passado como datetime "UTC" ingênuo
            s = (start + self.offset).replace(tzinfo=UTC)
            e = (end + self.offset).replace(tzinfo=UTC)
            data = self.mt5.copy_rates_range(symbol, tf, s, e)
        finally:
            self.lock.release()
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
                    if token and self.headers.get("X-Bridge-Token") != token:
                        # sem token, só o essencial (o healthcheck do Docker não manda token)
                        h = {"ok": h.get("ok", False), "connected": h.get("connected", False)}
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
        launcher=launch_detached,
    )


def main() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(asctime)s %(levelname)s %(message)s")
    host = os.environ.get("BRIDGE_HOST", "0.0.0.0")
    port = int(os.environ.get("BRIDGE_PORT", "8765"))
    token = os.environ.get("BRIDGE_TOKEN") or None
    if not token and host not in ("127.0.0.1", "localhost") and os.environ.get("MT5_FAKE") != "1":
        log.error("BRIDGE_TOKEN é obrigatório quando a ponte escuta fora de 127.0.0.1; encerrando")
        sys.exit(2)
    client = build_client()
    if isinstance(client, Mt5Client):
        threading.Thread(target=connection_loop, args=(client, threading.Event()), daemon=True).start()
    # HTTPServer de uma thread só; o acesso ao MT5 é serializado por client.lock.
    server = HTTPServer((host, port), make_handler(client, token))
    log.info("ponte MT5 ouvindo em %s:%s", host, port)
    server.serve_forever()


if __name__ == "__main__":
    main()
