"""Ponte MT5: o único processo que fala com o terminal MetaTrader 5.

Roda com o Python *do Windows* (sob Wine no container, ou numa VPS Windows),
porque o pacote `MetaTrader5` só existe para Windows. Usa só a biblioteca padrão
além dele, para facilitar a instalação sob Wine.

Dados:
  GET /health                         estado do terminal e da conta
  GET /rates?symbol=WIN$&timeframe=M1&start=<ISO UTC>&end=<ISO UTC>
Ordens (só com token, e SÓ EM CONTA DEMO: a trava está no código, não em configuração):
  GET  /positions                     posições abertas pelo robô
  GET  /deals?start=<ISO UTC>&end=<ISO UTC>   negócios do robô
  POST /order  {"id", "root": "WIN"|"WDO", "side": "buy"|"sell", "volume", "sl", "tp"}
               ordem a mercado; sl (obrigatório) e tp são distâncias em pontos
  POST /stop   {"ticket", "sl"}       aproxima o stop (preço) de uma posição do robô; nunca afasta
  POST /close  {"root": "WIN"}        fecha as posições do robô no ativo (sem root: todas)

Variáveis de ambiente:
  MT5_LOGIN, MT5_PASSWORD, MT5_SERVER   conta (demo na Fase 1)
  MT5_PATH                              caminho do terminal64.exe (opcional)
  MT5_SERVER_UTC_OFFSET_HOURS           fuso do servidor da corretora (B3: -3)
  BRIDGE_TOKEN                          se definido, exigido no header X-Bridge-Token
  BRIDGE_HOST / BRIDGE_PORT             padrão 0.0.0.0:8765
  BRIDGE_MAX_VOLUME                     máximo de contratos por ordem (padrão 1)
  MT5_FAKE=1                            gera candles sintéticos, sem MT5 (desenvolvimento)
"""

import json
import logging
import math
import os
import random
import re
import sys
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

log = logging.getLogger("bridge_mt5")

TIMEFRAMES = {"M1": 60, "M5": 300, "M15": 900, "H1": 3600, "D1": 86400}
MAX_RANGE = timedelta(days=31)

MAGIC = 20261221  # marca as ordens do robô; posições manuais nunca são tocadas
MONTH_CODES = "FGHJKMNQUVXZ"  # jan..dez
CONTRACT_RE = {root: re.compile(rf"^{root}([{MONTH_CODES}])(\d\d)$") for root in ("WIN", "WDO")}
RET_PLACED, RET_DONE, RET_PARTIAL, RET_INVALID_FILL = 10008, 10009, 10010, 10030
RETCODE_HINTS = {
    10016: "stop inválido para o preço atual",
    10017: "negociação desativada para este ativo ou conta",
    10018: "mercado fechado; os minicontratos abrem às 9h em dia útil",
    10019: "saldo ou margem insuficiente na conta demo",
    10026: "a corretora desativou o robô (algotrading) nesta conta",
    10027: "o botão Algo Trading está desligado no MetaTrader 5",
    10031: "terminal sem conexão com a corretora",
    10044: "a corretora só aceita fechar posição neste ativo",
}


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
    lines += ["KeepPrivate=1", "NewsEnable=0", "[Experts]", "Enabled=1", "AllowDllImport=0"]
    # Liga o Algo Trading e não o desliga na troca de conta (o login automático conta como troca).
    lines += ["AllowLiveTrading=1", "Account=0", "Profile=0"]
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
        self._orders: set[str] = set()
        self.poll_s = 0.25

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
                "algo_trading": bool(getattr(term, "trade_allowed", False)),
                "python_api_blocked": bool(getattr(term, "tradeapi_disabled", False)),
                "balance": getattr(acc, "balance", None),
                "equity": getattr(acc, "equity", None),
                "move_stop": True,  # esta versão tem a rota /stop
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

    # ---------------- ordens (só conta demo) ----------------

    @contextmanager
    def _locked(self):
        if not self.lock.acquire(timeout=30):
            raise BridgeError(503, "ponte ocupada (conectando ao MT5)")
        try:
            self._require_ready()
            yield
        finally:
            self.lock.release()

    def _require_demo(self) -> None:
        """Conferido com a trava na mão, imediatamente antes de cada envio."""
        acc = self.mt5.account_info()
        if acc is None:
            raise BridgeError(503, "não consegui ler a conta no MT5; nenhuma ordem enviada")
        if acc.trade_mode != 0:
            raise BridgeError(403, "RECUSADO: a conta logada não é demo; nenhuma ordem enviada")
        if self.login and int(acc.login) != int(self.login):
            raise BridgeError(403, f"RECUSADO: conta logada ({acc.login}) diferente da configurada")

    def _require_algo_enabled(self) -> None:
        term = self.mt5.terminal_info()
        if term is None or not term.connected:
            raise BridgeError(503, RETCODE_HINTS[10031])
        if getattr(term, "tradeapi_disabled", False):
            raise BridgeError(
                409,
                "o MetaTrader bloqueia ordens via Python: desmarque em Ferramentas > Opções > Expert Advisors",
            )
        if not term.trade_allowed:
            raise BridgeError(409, RETCODE_HINTS[10027])

    def _robot_positions(self, root: str | None = None) -> list:
        found = self.mt5.positions_get()
        if found is None:
            raise BridgeError(502, f"positions_get falhou: {self.mt5.last_error()}")
        return [p for p in found if p.magic == MAGIC and (root is None or p.symbol.startswith(root))]

    def _current_contract(self, root: str) -> str:
        """WIN$ é uma série contínua e não negocia: escolhe o contrato aberto que vence primeiro."""
        now = datetime.now(UTC) + self.offset
        options = []
        for s in self.mt5.symbols_get(f"{root}*") or ():
            m = CONTRACT_RE[root].match(s.name)
            if not m or s.trade_mode != self.mt5.SYMBOL_TRADE_MODE_FULL:
                continue
            if s.expiration_time:
                expiry = datetime.fromtimestamp(s.expiration_time, UTC)
            else:  # corretora não informou: WIN vence perto do dia 15, WDO no 1º dia útil
                month = MONTH_CODES.index(m[1]) + 1
                expiry = datetime(2000 + int(m[2]), month, 12 if root == "WIN" else 1, tzinfo=UTC)
            if expiry.date() > now.date():
                options.append((expiry, s.name))
        if not options:
            raise BridgeError(404, f"nenhum contrato de {root} aberto para negociação")
        return min(options)[1]

    def _tick(self, symbol: str):
        if not self.mt5.symbol_select(symbol, True):
            raise BridgeError(404, f"símbolo não encontrado: {symbol}")
        for _ in range(20):
            tick = self.mt5.symbol_info_tick(symbol)
            if tick and tick.bid > 0 and tick.ask > 0:
                return tick
            time.sleep(self.poll_s)
        raise BridgeError(409, f"sem preço de compra e venda para {symbol}; {RETCODE_HINTS[10018]}")

    def _send(self, request: dict):
        """Escolhe o preenchimento aceito pelo ativo e envia UMA vez. Nunca reenvia:
        se a resposta se perder, a ordem pode ter sido executada."""
        mt5 = self.mt5
        check = None
        for filling in (mt5.ORDER_FILLING_RETURN, mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK):
            request["type_filling"] = filling
            check = mt5.order_check(request)
            if check is None or check.retcode != RET_INVALID_FILL:
                break
        if check is None:
            raise BridgeError(502, f"order_check falhou: {mt5.last_error()}; nenhuma ordem enviada")
        if check.retcode != 0:
            raise self._retcode_error(check)
        self._require_demo()
        res = mt5.order_send(request)
        if res is None:
            raise BridgeError(502, f"SEM RESPOSTA do envio ({mt5.last_error()}); confira a posição no MetaTrader")
        if res.retcode not in (RET_PLACED, RET_DONE, RET_PARTIAL):
            raise self._retcode_error(res)
        return res

    @staticmethod
    def _retcode_error(res) -> BridgeError:
        hint = RETCODE_HINTS.get(res.retcode)
        return BridgeError(409, f"ordem recusada: código {res.retcode} ({res.comment})" + (f". {hint}" if hint else ""))

    def _position_dict(self, p) -> dict:
        return {
            "ticket": p.ticket,
            "symbol": p.symbol,
            "side": "buy" if p.type == self.mt5.POSITION_TYPE_BUY else "sell",
            "volume": p.volume,
            "price_open": p.price_open,
            "price_current": p.price_current,
            "sl": p.sl,
            "tp": p.tp,
            "profit": p.profit,
        }

    def positions(self) -> list[dict]:
        with self._locked():
            return [self._position_dict(p) for p in self._robot_positions()]

    def deals(self, start: datetime, end: datetime) -> list[dict]:
        with self._locked():
            s = (start + self.offset).replace(tzinfo=UTC)
            e = (end + self.offset).replace(tzinfo=UTC)
            found = self.mt5.history_deals_get(s, e)
            if found is None:
                raise BridgeError(502, f"history_deals_get falhou: {self.mt5.last_error()}")
            # Saídas por stop podem vir sem a marca do robô: valem as da mesma posição.
            mine = {d.position_id for d in found if d.magic == MAGIC}
            shift = int(self.offset.total_seconds())
            return [
                {
                    "ticket": d.ticket,
                    "position_id": d.position_id,
                    "time": int(d.time) - shift,
                    "symbol": d.symbol,
                    "side": "buy" if d.type == self.mt5.DEAL_TYPE_BUY else "sell",
                    "entry": "in" if d.entry == self.mt5.DEAL_ENTRY_IN else "out",
                    "volume": d.volume,
                    "price": d.price,
                    "profit": d.profit,
                    "costs": d.commission + d.swap + d.fee,
                }
                for d in found
                if d.position_id in mine
            ]

    def open_market(self, order_id: str, root: str, side: str, volume: float, sl: float, tp: float) -> dict:
        mt5 = self.mt5
        with self._locked():
            if order_id in self._orders:
                raise BridgeError(409, f"a ordem {order_id} já foi enviada; não repito")
            self._require_demo()
            self._require_algo_enabled()
            # Em conta netting, qualquer posição no ativo (até manual) se misturaria com a do robô.
            existing = mt5.positions_get()
            if existing is None:
                raise BridgeError(502, f"positions_get falhou: {mt5.last_error()}; nenhuma ordem enviada")
            if any(p.symbol.startswith(root) for p in existing):
                raise BridgeError(409, f"já existe posição aberta em {root}; nenhuma ordem enviada")
            symbol = self._current_contract(root)
            tick = self._tick(symbol)
            step = mt5.symbol_info(symbol).trade_tick_size or (5.0 if root == "WIN" else 0.5)
            sign = 1 if side == "buy" else -1
            price = tick.ask if side == "buy" else tick.bid
            request = {
                "action": mt5.TRADE_ACTION_DEAL,
                "symbol": symbol,
                "volume": float(volume),
                "type": mt5.ORDER_TYPE_BUY if side == "buy" else mt5.ORDER_TYPE_SELL,
                "price": price,
                "sl": round((price - sign * sl) / step) * step,
                "tp": round((price + sign * tp) / step) * step if tp else 0.0,
                "deviation": 10,
                "magic": MAGIC,
                "comment": f"trbot {order_id}"[:27],
                "type_time": mt5.ORDER_TIME_DAY,
            }
            self._orders.add(order_id)
            self._send(request)
            log.info("ordem enviada: %s %s %s id=%s", side, volume, symbol, order_id)
            pos = self._wait_position(symbol)
            if pos is None:
                raise BridgeError(502, "ordem aceita, mas a posição não apareceu em 10 s; confira no MetaTrader")
            if not pos.sl:
                pos = self._protect_or_close(pos, request)
            return self._position_dict(pos)

    def _wait_position(self, symbol: str):
        for _ in range(40):
            for p in self._robot_positions():
                if p.symbol == symbol:
                    return p
            time.sleep(self.poll_s)
        return None

    def _protect_or_close(self, pos, request: dict):
        """A corretora abriu a posição sem o stop: coloca agora ou fecha."""
        self.mt5.order_send(
            {
                "action": self.mt5.TRADE_ACTION_SLTP,
                "symbol": pos.symbol,
                "position": pos.ticket,
                "sl": request["sl"],
                "tp": request["tp"],
                "magic": MAGIC,
            }
        )
        for _ in range(12):
            current = [p for p in self._robot_positions() if p.ticket == pos.ticket]
            if current and current[0].sl:
                return current[0]
            time.sleep(self.poll_s)
        self._close_position(pos)
        raise BridgeError(502, "a corretora não aceitou o stop; fechei a posição por segurança")

    def move_stop(self, ticket: int, sl: float) -> dict:
        """Aproxima o stop. Se o preço já passou do novo stop, fecha a posição."""
        mt5 = self.mt5
        with self._locked():
            self._require_demo()
            found = [p for p in self._robot_positions() if p.ticket == ticket]
            if not found:
                raise BridgeError(404, f"posição {ticket} do robô não encontrada")
            pos = found[0]
            sign = 1 if pos.type == mt5.POSITION_TYPE_BUY else -1
            step = mt5.symbol_info(pos.symbol).trade_tick_size or (5.0 if pos.symbol.startswith("WIN") else 0.5)
            sl = round(sl / step) * step
            if pos.sl and sign * (sl - pos.sl) <= 0:
                return {"closed": False, "sl": pos.sl}
            tick = self._tick(pos.symbol)
            if sign * ((tick.bid if sign > 0 else tick.ask) - sl) <= 0:
                self._close_position(pos)
                return {"closed": True, "sl": sl}
            res = mt5.order_send(
                {
                    "action": mt5.TRADE_ACTION_SLTP,
                    "symbol": pos.symbol,
                    "position": pos.ticket,
                    "sl": sl,
                    "tp": pos.tp,
                    "magic": MAGIC,
                }
            )
            if res is None:
                raise BridgeError(502, f"sem resposta ao mover o stop ({mt5.last_error()})")
            if res.retcode not in (RET_PLACED, RET_DONE):
                raise self._retcode_error(res)
            log.info("stop movido: %s ticket=%s sl=%s", pos.symbol, pos.ticket, sl)
            return {"closed": False, "sl": sl}

    def _close_position(self, pos) -> None:
        mt5 = self.mt5
        tick = self._tick(pos.symbol)
        is_buy = pos.type == mt5.POSITION_TYPE_BUY
        self._send(
            {
                "action": mt5.TRADE_ACTION_DEAL,
                "symbol": pos.symbol,
                "position": pos.ticket,
                "volume": pos.volume,
                "type": mt5.ORDER_TYPE_SELL if is_buy else mt5.ORDER_TYPE_BUY,
                "price": tick.bid if is_buy else tick.ask,
                "deviation": 50,
                "magic": MAGIC,
                "comment": "trbot fecha",
                "type_time": mt5.ORDER_TIME_DAY,
            }
        )
        log.info("fechamento enviado: %s ticket=%s", pos.symbol, pos.ticket)

    def close(self, root: str | None) -> list[int]:
        """Fecha as posições do robô e confirma que sumiram. Devolve os tickets."""
        with self._locked():
            self._require_demo()
            targets = self._robot_positions(root)
            errors = []
            for p in targets:
                try:
                    self._close_position(p)
                except BridgeError as e:  # uma falha não impede de fechar as outras
                    errors.append(f"{p.symbol}: {e}")
            tickets = {p.ticket for p in targets}
            if errors:
                raise BridgeError(502, "não fechei tudo: " + "; ".join(errors))
            for _ in range(40):
                if not tickets & {p.ticket for p in self._robot_positions(root)}:
                    return sorted(tickets)
                time.sleep(self.poll_s)
            raise BridgeError(502, "fechamento enviado, mas a posição ainda aparece aberta; confira no MetaTrader")


class FakeClient:
    """Passeio aleatório determinístico, para testar o pipeline sem corretora."""

    def __init__(self):
        self._positions: list[dict] = []
        self._deals: list[dict] = []

    def health(self) -> dict:
        return {
            "ok": True,
            "connected": True,
            "server": "FAKE",
            "login": 0,
            "trade_mode": 0,
            "algo_trading": True,
            "python_api_blocked": False,
            "balance": 100000.0,
            "equity": 100000.0,
            "move_stop": True,
        }

    def positions(self) -> list[dict]:
        return list(self._positions)

    def deals(self, start: datetime, end: datetime) -> list[dict]:
        return [d for d in self._deals if start.timestamp() <= d["time"] < end.timestamp()]

    def _deal(self, pos: dict, side: str, entry: str, profit: float) -> None:
        self._deals.append(
            {
                "ticket": len(self._deals) + 1,
                "position_id": pos["ticket"],
                "time": int(time.time()),
                "symbol": pos["symbol"],
                "side": side,
                "entry": entry,
                "volume": pos["volume"],
                "price": pos["price_open"],
                "profit": profit,
                "costs": 0.0,
            }
        )

    def open_market(self, order_id: str, root: str, side: str, volume: float, sl: float, tp: float) -> dict:
        if any(p["symbol"].startswith(root) for p in self._positions):
            raise BridgeError(409, f"já existe posição aberta em {root}; nenhuma ordem enviada")
        price = 130000.0 if root == "WIN" else 5500.0
        sign = 1 if side == "buy" else -1
        pos = {
            "ticket": len(self._deals) + 1000,
            "symbol": f"{root}FAKE",
            "side": side,
            "volume": volume,
            "price_open": price,
            "price_current": price,
            "sl": price - sign * sl,
            "tp": price + sign * tp if tp else 0.0,
            "profit": 0.0,
        }
        self._positions.append(pos)
        self._deal(pos, side, "in", 0.0)
        return pos

    def move_stop(self, ticket: int, sl: float) -> dict:
        for p in self._positions:
            if p["ticket"] == ticket:
                p["sl"] = sl
                return {"closed": False, "sl": sl}
        raise BridgeError(404, f"posição {ticket} do robô não encontrada")

    def close(self, root: str | None) -> list[int]:
        gone = [p for p in self._positions if root is None or p["symbol"].startswith(root)]
        for p in gone:
            self._positions.remove(p)
            self._deal(p, "sell" if p["side"] == "buy" else "buy", "out", -1.0)
        return [p["ticket"] for p in gone]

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


def parse_order(body: dict, max_volume: float) -> dict:
    root, side, order_id = body.get("root"), body.get("side"), body.get("id")
    if root not in CONTRACT_RE:
        raise BridgeError(400, "root precisa ser WIN ou WDO")
    if side not in ("buy", "sell"):
        raise BridgeError(400, "side precisa ser buy ou sell")
    if not isinstance(order_id, str) or not order_id:
        raise BridgeError(400, "id da ordem ausente")
    try:
        volume, sl, tp = float(body.get("volume", 1)), float(body.get("sl", 0)), float(body.get("tp") or 0)
    except (TypeError, ValueError):
        raise BridgeError(400, "volume, sl e tp precisam ser números") from None
    if not (volume.is_integer() and 1 <= volume <= max_volume):
        raise BridgeError(400, f"volume inválido: de 1 a {max_volume:g} contrato(s)")
    if not (math.isfinite(sl) and sl > 0):
        raise BridgeError(400, "sl (stop em pontos) é obrigatório")
    if not (math.isfinite(tp) and tp >= 0):
        raise BridgeError(400, "tp inválido")
    return {"order_id": order_id, "root": root, "side": side, "volume": volume, "sl": sl, "tp": tp}


def parse_stop(body: dict) -> dict:
    ticket, sl = body.get("ticket"), body.get("sl")
    if type(ticket) is not int:
        raise BridgeError(400, "ticket inválido")
    if type(sl) not in (int, float) or not (math.isfinite(sl) and sl > 0):
        raise BridgeError(400, "sl (preço do stop) inválido")
    return {"ticket": ticket, "sl": float(sl)}


def make_handler(client, token: str | None):
    max_volume = float(os.environ.get("BRIDGE_MAX_VOLUME", "1"))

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

        def do_POST(self):
            try:
                # Ordens exigem token sempre, mesmo quando a leitura roda sem ele.
                if not token or self.headers.get("X-Bridge-Token") != token:
                    raise BridgeError(401, "token inválido")
                size = int(self.headers.get("Content-Length") or 0)
                if not 0 <= size <= 10_000:
                    raise BridgeError(400, "corpo inválido")
                try:
                    body = json.loads(self.rfile.read(size) or b"{}")
                except ValueError:
                    raise BridgeError(400, "JSON inválido") from None
                if not isinstance(body, dict):
                    raise BridgeError(400, "JSON inválido")
                if self.path == "/order":
                    return self._send(200, {"position": client.open_market(**parse_order(body, max_volume))})
                if self.path == "/stop":
                    return self._send(200, client.move_stop(**parse_stop(body)))
                if self.path == "/close":
                    root = body.get("root")
                    if root is not None and root not in CONTRACT_RE:
                        raise BridgeError(400, "root precisa ser WIN ou WDO")
                    return self._send(200, {"closed": client.close(root)})
                raise BridgeError(404, "rota não encontrada")
            except BridgeError as e:
                log.warning("ordem: %s", e)
                self._send(e.status, {"error": str(e)})
            except Exception as e:  # noqa: BLE001
                log.exception("erro na ponte")
                self._send(500, {"error": repr(e)})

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
                if url.path == "/positions":
                    return self._send(200, {"positions": client.positions()})
                if url.path == "/deals":
                    q = {k: v[0] for k, v in parse_qs(url.query).items()}
                    if "start" not in q or "end" not in q:
                        raise BridgeError(400, "parâmetros start e end são obrigatórios")
                    return self._send(200, {"deals": client.deals(parse_utc(q["start"]), parse_utc(q["end"]))})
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
