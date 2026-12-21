"""Backtest das estratégias nos candles M5 guardados no banco.

Entra na abertura do candle seguinte ao sinal, uma operação por pregão e por
estratégia. Se stop e alvo cabem no mesmo candle, conta o stop. Desconta custos."""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from . import market
from .market import Bar, Market
from .strategies import FLAT_AT, SPECS, STRATEGIES, Signal, evaluate

log = logging.getLogger(__name__)

# Aprovação para operar no modo "aprovadas"
MIN_TRADES, MIN_PROFIT_FACTOR = 40, 1.10


@dataclass(frozen=True)
class Trade:
    entry_ts: datetime
    exit_ts: datetime
    side: str
    entry: float
    exit: float
    reason: str  # stop, alvo, horario
    result: float  # R$ líquido, 1 contrato


def simulate(root: str, day: list[Bar], i: int, sig: Signal) -> Trade | None:
    """Executa o sinal do candle i a partir da abertura do candle i+1."""
    rest = day[i + 1 :]
    if not rest or rest[0].local >= FLAT_AT:
        return None
    entry = rest[0].open
    sign = 1 if sig.side == "buy" else -1
    stop, target = entry - sign * sig.sl, entry + sign * sig.tp
    exit_, reason, last = rest[-1].close, "horario", rest[-1]
    for b in rest:
        if b.local >= FLAT_AT:
            exit_, last = b.open, b
            break
        worst, best = (b.low, b.high) if sign > 0 else (b.high, b.low)
        if sign * (worst - stop) <= 0:
            # abriu além do stop: sai no preço de abertura, pior que o stop
            exit_ = min(b.open, stop) if sign > 0 else max(b.open, stop)
            reason, last = "stop", b
            break
        if sign * (best - target) >= 0:
            exit_, reason, last = target, "alvo", b
            break
    spec = SPECS[root]
    result = sign * (exit_ - entry) * spec.point_value - spec.cost
    return Trade(rest[0].ts, last.ts, sig.side, entry, exit_, reason, round(result, 2))


def run_strategy(name: str, m: Market) -> list[Trade]:
    trades = []
    for day in m.days:
        for i in range(len(day)):
            sig = evaluate(name, m, day, i)
            if sig:
                trade = simulate(m.root, day, i, sig)
                if trade:
                    trades.append(trade)
                break
    return trades


def _profit_factor(results: list[float]) -> float | None:
    losses = -sum(r for r in results if r < 0)
    return round(sum(r for r in results if r > 0) / losses, 3) if losses else None


def summarize(trades: list[Trade]) -> dict:
    results = [t.result for t in trades]
    equity = peak = drawdown = 0.0
    for r in results:
        equity += r
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    recent = results[len(results) * 2 // 3 :]  # o terço mais recente precisa se sustentar sozinho
    pf, pf_recent = _profit_factor(results), _profit_factor(recent)
    approved = len(results) >= MIN_TRADES and all(p is not None and p >= MIN_PROFIT_FACTOR for p in (pf, pf_recent))
    return {
        "trades": len(results),
        "wins": sum(r > 0 for r in results),
        "result": round(sum(results), 2),
        "recent_result": round(sum(recent), 2),
        "profit_factor": pf,
        "recent_profit_factor": pf_recent,
        "max_drawdown": round(drawdown, 2),
        "approved": approved,
    }


def run_all(conn, now: datetime | None = None, days: int = 730) -> list[dict]:
    """Roda tudo e guarda no banco. Cada rodada substitui a anterior."""
    now = now or datetime.now(UTC)
    # Só pregões encerrados: o dia de hoje pela metade distorceria a saída por horário.
    today = now.astimezone(market.BRT).replace(hour=0, minute=0, second=0, microsecond=0)
    out = []
    for root in SPECS:
        m = market.load(conn, root, now - timedelta(days=days), today)
        for name in STRATEGIES:
            trades = run_strategy(name, m)
            row = {
                "strategy": name,
                "root": root,
                "first_day": trades[0].entry_ts.astimezone(market.BRT).date() if trades else None,
                "last_day": trades[-1].entry_ts.astimezone(market.BRT).date() if trades else None,
                **summarize(trades),
            }
            _save(conn, row, trades)
            out.append(row)
    log.info("backtest concluído: %d combinações", len(out))
    return out


def _save(conn, row: dict, trades: list[Trade]) -> None:
    key = (row["strategy"], row["root"])
    cols = list(row)
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in cols if c not in ("strategy", "root"))
    with conn.transaction():
        conn.execute(
            f"INSERT INTO bot_backtests ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})"
            f" ON CONFLICT (strategy, root) DO UPDATE SET {updates}, ran_at = now()",
            list(row.values()),
        )
        conn.execute("DELETE FROM bot_backtest_trades WHERE strategy = %s AND root = %s", key)
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO bot_backtest_trades"
                " (strategy, root, entry_ts, exit_ts, side, entry, exit, reason, result)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                [(*key, t.entry_ts, t.exit_ts, t.side, t.entry, t.exit, t.reason, t.result) for t in trades],
            )
    conn.commit()
