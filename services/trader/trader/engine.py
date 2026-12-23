"""Robô automático na conta demo: a cada candle M5 fechado de WIN e WDO, avalia as
estratégias e envia no máximo uma ordem por estratégia, ativo e dia.

Modos (TRADER_AUTO): off (padrão), aprovadas (só as que passaram no backtest), todas,
ou uma lista de estratégia:ativo para observar na demo, ex. "mercados_fora_1h:WDO".

Com TRADER_REGRAS_M5 ligado, valem para todas as estratégias o filtro de tendência das
médias de 21 e 50 no M5 e o stop móvel de distância fixa, seguido a cada volta."""

import logging
from datetime import UTC, datetime, timedelta

from . import market, orders, store
from .bridge_client import BridgeClient, OrderError
from .strategies import (
    EXPLAINED,
    FLAT_AT,
    GRID_VERSION,
    RULES,
    SPECS,
    SR,
    STRATEGIES,
    Params,
    Signal,
    Verdict,
    apply_rules,
    base_name,
    evaluate,
    rules_offset,
    trailing_offset,
)

log = logging.getLogger(__name__)

ORDER_DONE = "ordem executada"
ALREADY_TRADED, ALREADY_OPEN = "já operou hoje", "já havia posição aberta no ativo"
REPEATED = (ALREADY_TRADED, ALREADY_OPEN)  # nas _sr o sinal dura vários candles: não registra cada um
MODES = ("off", "aprovadas", "todas")
MAX_BAR_AGE = timedelta(minutes=4)  # sinal velho não vale mais


def is_paused(conn) -> bool:
    row = conn.execute("SELECT value FROM bot_state WHERE key = 'pausado'").fetchone()
    conn.commit()
    return bool(row and row[0] == "sim")


def set_paused(conn, paused: bool) -> None:
    conn.execute(
        "INSERT INTO bot_state (key, value) VALUES ('pausado', %s)"
        " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
        ("sim" if paused else "nao",),
    )
    conn.commit()


def parse_mode(mode: str) -> set[tuple[str, str]] | None:
    """None para os modos fixos; senão, os pares (estratégia, ativo) da lista."""
    if mode in MODES:
        return None
    pairs = {tuple(part.strip().split(":")) for part in mode.split(",")}
    for pair in pairs:
        if len(pair) != 2 or pair[0] not in STRATEGIES or pair[1] not in SPECS:
            raise ValueError(f"TRADER_AUTO inválido: {mode!r}; use {', '.join(MODES)} ou estratégia:ativo")
    if len({(base_name(name), root) for name, root in pairs}) < len(pairs):
        raise ValueError(f"TRADER_AUTO inválido: {mode!r}; escolha uma só versão de cada estratégia por ativo")
    return pairs


class Engine:
    def __init__(self, conn, bridge: BridgeClient, mode: str, daily_loss_limit: float, m5_rules: bool = False):
        self.only = parse_mode(mode)
        if daily_loss_limit <= 0:
            raise ValueError("TRADER_DAILY_LOSS precisa ser maior que zero")
        self.conn, self.bridge, self.mode, self.limit = conn, bridge, mode, daily_loss_limit
        self.m5_rules = m5_rules
        self.blocked: dict[tuple[str, str], tuple] = {}  # última recusa por tendência já registrada
        self.seen: dict[str, datetime] = {}
        self.stop_error: str | None = None

    def step(self, now: datetime | None = None) -> None:
        now = now or datetime.now(UTC)
        local = now.astimezone(market.BRT)
        if local.weekday() >= 5:
            return
        positions = self.bridge.positions()
        if local.time() >= FLAT_AT:
            if positions:
                log.info("fim do pregão: fechando %d posição(ões)", len(positions))
                self.bridge.close()
            return
        day_result = self._day_result(local) + sum(p["profit"] for p in positions)
        if day_result <= -self.limit:
            if positions:
                log.warning("limite de perda do dia atingido (R$ %.2f): fechando tudo", day_result)
                self.bridge.close()
            return
        self._trail_stops(positions)  # também pausado: posição aberta continua protegida
        if self.mode == "off" or is_paused(self.conn):
            return
        for root in SPECS:
            self._check_root(root, now, local, positions)

    def _trail_stops(self, positions: list[dict]) -> None:
        for pos in positions:
            if self.m5_rules:
                self._trail_by_rules(pos)
                continue
            row = self.conn.execute(
                "SELECT root, trail_points, ts FROM bot_orders WHERE position_id = %s AND trail_points > 0",
                (pos.get("ticket"),),
            ).fetchone()
            if row is None:
                self.conn.commit()
                continue
            root, trail, ts = row
            first = ts.replace(minute=ts.minute - ts.minute % 5, second=0, microsecond=0)
            rows = self.conn.execute(
                "SELECT ts, open, high, low, close FROM candles WHERE source = 'mt5' AND symbol = %s"
                " AND timeframe = 'M5' AND ts >= %s ORDER BY ts",
                (f"{root}$", first),
            ).fetchall()
            self.conn.commit()
            offset = trailing_offset(pos["side"], trail, [market.Bar(*r) for r in rows])
            if offset is None:
                continue
            sign = 1 if pos["side"] == "buy" else -1
            target = pos["price_open"] + sign * offset
            # Tolera o arredondamento da ponte ao passo de preço (5 no WIN, 0,5 no WDO).
            if pos["sl"] and sign * (target - pos["sl"]) < (5 if root == "WIN" else 0.5):
                continue
            self._move_stop(pos, target)

    def _trail_by_rules(self, pos: dict) -> None:
        """Vale para toda posição do robô, inclusive as abertas antes de ligar as regras."""
        root, price = pos["symbol"][:3], pos.get("price_current")
        if root not in SPECS or not price:
            return
        sign = 1 if pos["side"] == "buy" else -1
        offset = rules_offset(root, sign * (price - pos["price_open"]))
        if offset is None:
            return
        target = pos["price_open"] + sign * offset
        if not pos["sl"] or sign * (target - pos["sl"]) >= (5 if root == "WIN" else 0.5):
            self._move_stop(pos, target)

    def _move_stop(self, pos: dict, target: float) -> None:
        try:
            done = self.bridge.move_stop(pos["ticket"], target)
            log.info("stop móvel %s: %s", pos["symbol"], "posição fechada" if done.get("closed") else done.get("sl"))
            self.stop_error = None
        except OrderError as e:  # o stop anterior continua valendo; tenta de novo na próxima volta
            if str(e) != self.stop_error:
                log.warning("não movi o stop de %s: %s", pos["symbol"], e)
            self.stop_error = str(e)

    def _day_result(self, local: datetime) -> float:
        start = local.replace(hour=0, minute=0, second=0, microsecond=0)
        row = self.conn.execute(
            "SELECT coalesce(sum(profit + costs), 0) FROM bot_deals WHERE ts >= %s", (start,)
        ).fetchone()
        self.conn.commit()
        return float(row[0])

    def _allowed(self, root: str) -> dict[str, Params]:
        """Estratégias liberadas, com a variação que o backtest escolheu."""
        rows = self.conn.execute(
            "SELECT strategy, params FROM bot_backtests WHERE root = %s AND grid_version = %s AND (approved OR %s)",
            (root, GRID_VERSION, self.mode != "aprovadas"),
        ).fetchall()
        self.conn.commit()
        found = dict(rows)
        names = [s for s in STRATEGIES if s in found and (self.only is None or (s, root) in self.only)]
        if self.mode == "aprovadas" and self.m5_rules:
            names = [s for s in names if s.endswith(RULES)]  # aprovada como vai operar, com as regras
        # Nos modos aprovadas e todas, uma versão (_sr, _movel, _15m, _ema) só entra se nenhuma anterior
        # da mesma estratégia está liberada; a original vem primeiro.
        first = {base_name(s): s for s in reversed(names)}
        return {s: Params(**found[s]) for s in names if first[base_name(s)] == s}

    def _check_root(self, root: str, now: datetime, local: datetime, positions: list[dict]) -> None:
        last = self.conn.execute(
            "SELECT max(ts) FROM candles WHERE source = 'mt5' AND symbol = %s AND timeframe = 'M5' AND ts > %s",
            (f"{root}$", now - timedelta(hours=1)),
        ).fetchone()[0]
        self.conn.commit()
        if last is None or self.seen.get(root) == last:
            return
        self.seen[root] = last
        if now - (last + market.M5) > MAX_BAR_AGE:
            return
        busy = any(p["symbol"].startswith(root) for p in positions)
        allowed = self._allowed(root)
        if busy and not EXPLAINED.keys() & allowed.keys():
            return
        m = market.load(self.conn, root, now - timedelta(days=16), now)  # 60 candles de 1 hora, com folga para feriados
        if not m.days:
            return
        today = m.days[-1]
        start = local.replace(hour=0, minute=0, second=0, microsecond=0)
        # Conta também as recusadas: uma recusa não vira tentativa a cada candle.
        done = {
            base_name(r[0])  # trocar de versão no meio do dia não dá direito a outra operação
            for r in self.conn.execute("SELECT strategy FROM bot_orders WHERE root = %s AND ts >= %s", (root, start))
        }
        self.conn.commit()
        i = len(today) - 1
        for name, params in allowed.items():
            verdict = EXPLAINED[name](m, today, i, params) if name in EXPLAINED else None
            sig = evaluate(name, params, m, today, i)
            if sig is None:
                reason = verdict.reason if verdict else None
            elif base_name(name) in done:
                reason = ALREADY_TRADED
            elif busy:
                reason = ALREADY_OPEN
            else:
                ready, reason = apply_rules(m, today, i, sig) if self.m5_rules else (sig, None)
                if ready:
                    reason = self._enter(name, root, ready)
                    busy = True  # uma posição por ativo, e uma tentativa por candle
                elif verdict is None:
                    # O sinal pode durar vários candles: registra a recusa uma vez por motivo e dia.
                    block = (local.date(), reason)
                    if self.blocked.get((name, root)) != block:
                        self.blocked[name, root] = block
                        verdict = Verdict(sig.side, reason, None, "")
            if verdict and (not name.endswith(SR) or reason not in REPEATED):
                accepted = reason == ORDER_DONE
                store.record_decision(self.conn, today[i].end, name, root, verdict, accepted, reason)
                log.info("decisão: %s %s %s: %s", name, verdict.side, root, reason)

    def _enter(self, name: str, root: str, sig: Signal) -> str:
        """Envia a ordem e devolve o desfecho em texto."""
        log.info("sinal: %s %s %s stop=%.1f alvo=%.1f", name, sig.side, root, sig.sl, sig.tp)
        try:
            # Sem alvo fixo, a saída depende do stop móvel: não entra se a ponte não sabe movê-lo.
            if sig.trail and not self.bridge.health().get("move_stop"):
                log.warning("%s não entrou: ponte sem stop móvel; rode o update.ps1 na VPS Windows", name)
                return "ponte desatualizada: rode o update.ps1"
            pos = orders.place(self.conn, self.bridge, name, root, sig.side, sig.sl, sig.tp, trail=sig.trail)
            log.info("ordem executada: %s a %s", pos["symbol"], pos["price_open"])
            return ORDER_DONE
        except OrderError as e:
            log.warning("ordem não executada (%s): %s", name, e)
            return f"ordem não executada: {e}"
