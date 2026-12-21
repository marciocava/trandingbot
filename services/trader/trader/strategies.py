"""Estratégias de entrada. Cada uma olha só o que já se sabia no fechamento do
candle `i` do pregão e devolve um Signal ou None. As mesmas funções rodam no
backtest e ao vivo. Os parâmetros são fixos, escolhidos antes de ver resultado."""

import statistics
from collections.abc import Callable
from dataclasses import dataclass
from datetime import time

from .market import Bar, Market


@dataclass(frozen=True)
class Spec:
    point_value: float  # R$ por ponto, 1 contrato
    min_stop: float
    max_stop: float
    cost: float  # R$ por operação completa: taxas mais 1 passo de preço de deslize em cada ponta (estimativa)


SPECS = {
    "WIN": Spec(point_value=0.20, min_stop=200, max_stop=800, cost=2.50),
    "WDO": Spec(point_value=10.0, min_stop=5, max_stop=15, cost=12.50),
}

FIRST_ENTRY, LAST_ENTRY = time(9, 30), time(16, 30)  # horário do fechamento do candle
FLAT_AT = time(17, 45)  # nada passa a noite aberto


@dataclass(frozen=True)
class Signal:
    side: str  # buy, sell
    sl: float  # pontos
    tp: float


def _signal(root: str, up: bool, stop: float, reward: float = 1.5) -> Signal:
    spec = SPECS[root]
    sl = min(max(stop, spec.min_stop), spec.max_stop)
    return Signal("buy" if up else "sell", sl, reward * sl)


def _avg_range(day: list[Bar], i: int, n: int = 12) -> float:
    part = day[max(0, i - n + 1) : i + 1]
    return sum(b.high - b.low for b in part) / len(part)


def opening_breakout(m: Market, day: list[Bar], i: int) -> Signal | None:
    """Rompimento da faixa das 9h às 9h30, até o meio-dia. Stop do tamanho da faixa."""
    opening = [b for b in day[:7] if time(9) <= b.local < time(9, 30)]
    if len(opening) < 5 or i < 1 or not time(9, 30) <= day[i].local < time(12):
        return None
    high, low = max(b.high for b in opening), min(b.low for b in opening)
    prev, cur = day[i - 1].close, day[i].close
    if prev <= high < cur:
        return _signal(m.root, True, high - low)
    if prev >= low > cur:
        return _signal(m.root, False, high - low)
    return None


def _move_score(closes: list[float], step: int = 6) -> float | None:
    """Movimento dos últimos 30 min, em desvios-padrão dos movimentos recentes de 30 min."""
    moves = [closes[k] / closes[k - step] - 1 for k in range(step, len(closes))]
    sd = statistics.pstdev(moves[:-1])
    return moves[-1] / sd if sd > 0 else None


def _catch_up(m: Market, day: list[Bar], i: int, drivers: dict[str, int]) -> Signal | None:
    """Os mercados de fora andaram forte e o contrato daqui ainda não acompanhou."""
    if i < 12:
        return None
    scores = []
    for sym, sign in drivers.items():
        closes = m.external[sym].visible(day[i].end, 100)
        score = _move_score(closes) if closes else None
        if score is None:
            return None
        scores.append(sign * score)
    outside = sum(scores) / len(scores)
    if abs(outside) < 1.5:
        return None
    up = outside > 0
    unit = _avg_range(day, i)
    moved = (day[i].close - day[i - 6].close) * (1 if up else -1)
    if unit <= 0 or moved > unit:
        return None
    return _signal(m.root, up, 3 * unit)


def outside_markets(m: Market, day: list[Bar], i: int) -> Signal | None:
    """WIN segue Nasdaq e S&P. WDO segue o DXY e anda ao contrário do S&P."""
    return _catch_up(m, day, i, {"NQ=F": 1, "ES=F": 1} if m.root == "WIN" else {"DX-Y.NYB": 1, "ES=F": -1})


def bitcoin(m: Market, day: list[Bar], i: int) -> Signal | None:
    """Bitcoin como termômetro de risco: a favor do WIN, contra o WDO."""
    return _catch_up(m, day, i, {"BTCUSDT": 1 if m.root == "WIN" else -1})


STRATEGIES: dict[str, Callable[[Market, list[Bar], int], Signal | None]] = {
    "rompimento": opening_breakout,
    "mercados_fora": outside_markets,
    "bitcoin": bitcoin,
}


def evaluate(name: str, m: Market, day: list[Bar], i: int) -> Signal | None:
    """Estratégia mais os filtros comuns: horário e agenda de alto impacto."""
    end = day[i].end
    local_end = (day[i].local.hour, day[i].local.minute + 5)
    if not (FIRST_ENTRY.hour, FIRST_ENTRY.minute) <= local_end <= (LAST_ENTRY.hour, LAST_ENTRY.minute):
        return None
    if m.near_event(end):
        return None
    return STRATEGIES[name](m, day, i)
