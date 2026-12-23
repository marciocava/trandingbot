"""Backtest das estratégias nos candles M5 guardados no banco.

Entra na abertura do candle seguinte ao sinal, uma operação por pregão e por
estratégia. Se stop e alvo cabem no mesmo candle, conta o stop. Desconta custos.

Como uma estratégia é aprovada:
1. As variações de GRID são comparadas só com dados ANTES de HOLDOUT, em dois trechos.
   Vale o pior dos dois, e pelo menos metade das variações precisa dar lucro: uma
   única variação boa no meio de ruins costuma ser sorte.
2. Só a escolhida é testada no período de prova (de HOLDOUT em diante), que não
   participou da escolha. As datas são fixas para ninguém ajustar olhando a prova."""

import logging
import math
import statistics
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from psycopg.types.json import Jsonb

from . import market
from .market import Bar, Market
from .strategies import (
    FLAT_AT,
    GRID,
    GRID_VERSION,
    SPECS,
    Params,
    Signal,
    base_name,
    evaluate,
    rules_offset,
    same_params_as,
    trailing_offset,
)

log = logging.getLogger(__name__)

VALIDATION = datetime(2026, 1, 1, tzinfo=market.BRT)
HOLDOUT = datetime(2026, 7, 1, tzinfo=market.BRT)
MIN_TRADES = 30  # em cada trecho
MIN_PROFIT_FACTOR = 1.10
MIN_T = 1.0  # na prova: ganho médio de pelo menos 1 erro-padrão acima de zero


@dataclass(frozen=True)
class Trade:
    entry_ts: datetime
    exit_ts: datetime
    side: str
    entry: float
    exit: float
    reason: str  # stop, stop móvel, alvo, horario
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
    stop_reason = "stop"
    for k, b in enumerate(rest):
        if b.local >= FLAT_AT:
            exit_, last = b.open, b
            break
        worst, best = (b.low, b.high) if sign > 0 else (b.high, b.low)
        if sign * (worst - stop) <= 0:
            # abriu além do stop: sai no preço de abertura, pior que o stop
            exit_ = min(b.open, stop) if sign > 0 else max(b.open, stop)
            reason, last = stop_reason, b
            break
        if sig.tp and sign * (best - target) >= 0:
            exit_, reason, last = target, "alvo", b
            break
        if sig.trigger:
            # O stop das regras segue o preço dentro do candle. Sem os negócios, supõe o caminho
            # usual: candle a favor vai primeiro contra e depois a favor; candle contra, o inverso.
            offset = rules_offset(root, sign * (best - entry))
            if offset is not None and offset > sign * (stop - entry):
                stop, stop_reason = entry + sign * offset, "stop móvel"
                after = b.close if sign * (b.close - b.open) >= 0 else worst
                if sign * (after - stop) <= 0:
                    exit_, reason, last = stop, stop_reason, b
                    break
            continue
        # O stop móvel da estratégia só anda com o candle fechado, como o robô faz ao vivo.
        offset = trailing_offset(sig.side, sig.trail, rest[: k + 1]) if sig.trail else None
        if offset is not None and offset > sign * (stop - entry):
            stop, stop_reason = entry + sign * offset, "stop móvel"
    spec = SPECS[root]
    result = sign * (exit_ - entry) * spec.point_value - spec.cost
    return Trade(rest[0].ts, last.ts, sig.side, entry, exit_, reason, round(result, 2))


def run_strategy(name: str, params: Params, m: Market) -> list[Trade]:
    trades = []
    for day in m.days:
        for i in range(len(day)):
            sig = evaluate(name, params, m, day, i)
            if sig:
                trade = simulate(m.root, day, i, sig)
                if trade:
                    trades.append(trade)
                break
    return trades


def _profit_factor(results: list[float]) -> float | None:
    losses = -sum(r for r in results if r < 0)
    return round(sum(r for r in results if r > 0) / losses, 3) if losses else None


def _t_stat(results: list[float]) -> float:
    if len(results) < 2:
        return 0.0
    sd = statistics.stdev(results)
    return statistics.fmean(results) / sd * math.sqrt(len(results)) if sd > 0 else 0.0


def _good(results: list[float]) -> bool:
    pf = _profit_factor(results)
    return len(results) >= MIN_TRADES and sum(results) > 0 and (pf is None or pf >= MIN_PROFIT_FACTOR)


def split(trades: list[Trade]) -> tuple[list[float], list[float], list[float]]:
    """Resultados em (ajuste, conferência, prova)."""
    return (
        [t.result for t in trades if t.entry_ts < VALIDATION],
        [t.result for t in trades if VALIDATION <= t.entry_ts < HOLDOUT],
        [t.result for t in trades if t.entry_ts >= HOLDOUT],
    )


def choose(name: str, m: Market, fixed: Params | None = None) -> tuple[Params, bool]:
    """Melhor variação sem olhar a prova (ou a `fixed`), e se a família inteira se sustentou."""
    before = replace(m, days=[d for d in m.days if d[0].ts < HOLDOUT])
    ranked = []
    for k, params in enumerate(GRID[name]):
        fit, check, _ = split(run_strategy(name, params, before))
        ranked.append((min(_t_stat(fit), _t_stat(check)), -k, params, _good(fit) and _good(check), sum(fit + check)))
    best = max((r for r in ranked if fixed is None or r[2] == fixed), key=lambda r: r[:2])
    broad = 2 * sum(r[4] > 0 for r in ranked) >= len(ranked)
    return best[2], best[3] and broad


def summarize(trades: list[Trade], chosen_ok: bool) -> dict:
    results = [t.result for t in trades]
    equity = peak = drawdown = 0.0
    for r in results:
        equity += r
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    fit, check, proof = split(trades)
    approved = chosen_ok and _good(proof) and _t_stat(proof) >= MIN_T
    if approved:
        status = "aprovada"
    elif min(len(fit), len(check), len(proof)) < MIN_TRADES:
        status = "poucos dados"
    elif not chosen_ok:
        status = "reprovada no ajuste"
    else:
        status = "reprovada na prova"
    return {
        "trades": len(results),
        "wins": sum(r > 0 for r in results),
        "result": round(sum(results), 2),
        "recent_trades": len(proof),
        "recent_result": round(sum(proof), 2),
        "profit_factor": _profit_factor(results),
        "recent_profit_factor": _profit_factor(proof),
        "max_drawdown": round(drawdown, 2),
        "approved": approved,
        "status": status,
    }


def _saved_choice(conn, name: str, root: str) -> tuple[Params, bool] | None:
    row = conn.execute(
        "SELECT params, chosen_ok FROM bot_backtests WHERE strategy = %s AND root = %s AND grid_version = %s",
        (name, root, GRID_VERSION),
    ).fetchone()
    conn.commit()
    return (Params(**row[0]), row[1]) if row else None


def run_all(conn, now: datetime | None = None, days: int = 1095, research: bool = False) -> list[dict]:
    """Roda tudo e guarda no banco. A escolha de variações (lenta) só é refeita com
    `research` ou quando GRID_VERSION muda; no dia a dia, só atualiza os resultados."""
    now = now or datetime.now(UTC)
    # Só pregões encerrados: o dia de hoje pela metade distorceria a saída por horário.
    today = now.astimezone(market.BRT).replace(hour=0, minute=0, second=0, microsecond=0)
    out = []
    for root in SPECS:
        m = market.load(conn, root, now - timedelta(days=days), today)
        chosen: dict[str, Params] = {}
        for name in sorted(GRID, key=lambda n: (list(GRID).index(base_name(n)), n)):
            fixed = chosen.get(same_params_as(name))
            saved = None if research else _saved_choice(conn, name, root)
            if saved and fixed and saved[0] != fixed:
                saved = None
            params, chosen_ok = saved or choose(name, m, fixed)
            chosen[name] = params
            trades = run_strategy(name, params, m)
            row = {
                "strategy": name,
                "root": root,
                "first_day": trades[0].entry_ts.astimezone(market.BRT).date() if trades else None,
                "last_day": trades[-1].entry_ts.astimezone(market.BRT).date() if trades else None,
                **summarize(trades, chosen_ok),
                "chosen_ok": chosen_ok,
                "params": Jsonb(params.to_dict()),
                "grid_version": GRID_VERSION,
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
