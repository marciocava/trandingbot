"""Robô automático na conta demo: a cada candle M5 fechado de WIN e WDO, avalia as
estratégias e envia no máximo uma ordem por estratégia, ativo e dia.

Modos (TRADER_AUTO): off (padrão), aprovadas (só as que passaram no backtest), todas,
ou uma lista de estratégia:ativo para observar na demo, ex. "mercados_fora_1h:WDO"."""

import logging
from datetime import UTC, datetime, timedelta

from . import market, orders
from .bridge_client import BridgeClient, OrderError
from .strategies import FLAT_AT, GRID_VERSION, SPECS, STRATEGIES, Params, evaluate

log = logging.getLogger(__name__)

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
    return pairs


class Engine:
    def __init__(self, conn, bridge: BridgeClient, mode: str, daily_loss_limit: float):
        self.only = parse_mode(mode)
        if daily_loss_limit <= 0:
            raise ValueError("TRADER_DAILY_LOSS precisa ser maior que zero")
        self.conn, self.bridge, self.mode, self.limit = conn, bridge, mode, daily_loss_limit
        self.seen: dict[str, datetime] = {}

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
        if self.mode == "off" or is_paused(self.conn):
            return
        for root in SPECS:
            self._check_root(root, now, local, positions)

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
        return {
            s: Params(**found[s]) for s in STRATEGIES if s in found and (self.only is None or (s, root) in self.only)
        }

    def _check_root(self, root: str, now: datetime, local: datetime, positions: list[dict]) -> None:
        last = self.conn.execute(
            "SELECT max(ts) FROM candles WHERE source = 'mt5' AND symbol = %s AND timeframe = 'M5' AND ts > %s",
            (f"{root}$", now - timedelta(hours=1)),
        ).fetchone()[0]
        self.conn.commit()
        if last is None or self.seen.get(root) == last:
            return
        self.seen[root] = last
        if now - (last + market.M5) > MAX_BAR_AGE or any(p["symbol"].startswith(root) for p in positions):
            return
        m = market.load(self.conn, root, now - timedelta(days=7), now)
        if not m.days:
            return
        today = m.days[-1]
        start = local.replace(hour=0, minute=0, second=0, microsecond=0)
        # Conta também as recusadas: uma recusa não vira tentativa a cada candle.
        done = {
            r[0]
            for r in self.conn.execute("SELECT strategy FROM bot_orders WHERE root = %s AND ts >= %s", (root, start))
        }
        self.conn.commit()
        for name, params in self._allowed(root).items():
            if name in done:
                continue
            sig = evaluate(name, params, m, today, len(today) - 1)
            if sig is None:
                continue
            log.info("sinal: %s %s %s stop=%.1f alvo=%.1f", name, sig.side, root, sig.sl, sig.tp)
            try:
                pos = orders.place(self.conn, self.bridge, name, root, sig.side, sig.sl, sig.tp)
                log.info("ordem executada: %s a %s", pos["symbol"], pos["price_open"])
            except OrderError as e:
                log.warning("ordem não executada (%s): %s", name, e)
            return  # uma posição por ativo
