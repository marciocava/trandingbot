"""Estratégias de entrada. Cada uma olha só o que já se sabia no fechamento do
candle `i` do pregão e devolve um Signal ou None. As mesmas funções rodam no
backtest e ao vivo. GRID lista as poucas variações que a pesquisa pode comparar."""

import itertools
import statistics
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import time

from .market import Bar, Market, Series


@dataclass(frozen=True)
class Spec:
    point_value: float  # R$ por ponto, 1 contrato
    min_stop: float
    max_stop: float
    cost: float  # R$ por operação completa: taxas mais 1 passo de preço de deslize em cada ponta (estimativa)


SPECS = {
    "WIN": Spec(point_value=0.20, min_stop=200, max_stop=1200, cost=2.50),
    "WDO": Spec(point_value=10.0, min_stop=5, max_stop=25, cost=12.50),
}

FIRST_ENTRY, LAST_ENTRY = time(9, 30), time(16, 30)  # horário do fechamento do candle
FLAT_AT = time(17, 45)  # nada passa a noite aberto


@dataclass(frozen=True)
class Signal:
    side: str  # buy, sell
    sl: float  # pontos
    tp: float


@dataclass(frozen=True)
class Params:
    stop: float  # múltiplo da medida de oscilação da estratégia
    reward: float  # alvo, em múltiplos do stop
    threshold: float = 0.0  # força mínima do movimento
    trend: bool = False  # exige Nasdaq/S&P/DXY (1 h) na mesma direção

    def to_dict(self) -> dict:
        return asdict(self)


def _signal(root: str, up: bool, unit: float, p: Params) -> Signal:
    spec = SPECS[root]
    sl = min(max(p.stop * unit, spec.min_stop), spec.max_stop)
    return Signal("buy" if up else "sell", sl, p.reward * sl)


def _memo(m: Market, kind: str, bar: Bar, compute):
    key = (kind, bar.ts)
    if key not in m.memo:
        m.memo[key] = compute()
    return m.memo[key]


def _avg_range(day: list[Bar], i: int, n: int = 12) -> float:
    part = day[max(0, i - n + 1) : i + 1]
    return sum(b.high - b.low for b in part) / len(part)


# ---------------- faixa de abertura ----------------


def _opening(day: list[Bar], i: int) -> tuple[float, float] | None:
    if i < 1 or not time(9, 30) <= day[i].local < time(12):
        return None
    opening = [b for b in day[:7] if time(9) <= b.local < time(9, 30)]
    if len(opening) < 5:
        return None
    return max(b.high for b in opening), min(b.low for b in opening)


def opening_breakout(m: Market, day: list[Bar], i: int, p: Params) -> Signal | None:
    """Rompimento da faixa das 9h às 9h30, até o meio-dia."""
    rng = _opening(day, i)
    if rng is None:
        return None
    high, low = rng
    prev, cur = day[i - 1].close, day[i].close
    up = prev <= high < cur
    if not up and not prev >= low > cur:
        return None
    if p.trend:
        score = _outside_h1(m, day, i)
        if score is None or score * (1 if up else -1) <= 0:
            return None
    return _signal(m.root, up, high - low, p)


def false_breakout(m: Market, day: list[Bar], i: int, p: Params) -> Signal | None:
    """Saiu da faixa de abertura e voltou para dentro: aposta na volta."""
    rng = _opening(day, i)
    if rng is None or day[i - 1].local < time(9, 30):
        return None
    high, low = rng
    prev, cur = day[i - 1].close, day[i].close
    if prev > high >= cur > low:
        return _signal(m.root, False, high - low, p)
    if prev < low <= cur < high:
        return _signal(m.root, True, high - low, p)
    return None


# ---------------- mercados de fora ----------------


def _move_score(closes: list[float], step: int) -> float | None:
    """Último movimento de `step` candles, em desvios-padrão dos movimentos recentes iguais."""
    moves = [closes[k] / closes[k - step] - 1 for k in range(step, len(closes))]
    mean = statistics.fmean(moves[:-1])
    sd = (sum((x - mean) ** 2 for x in moves[:-1]) / (len(moves) - 1)) ** 0.5
    return moves[-1] / sd if sd > 0 else None


def _outside(series: dict[str, Series], drivers: dict[str, int], now, step: int) -> float | None:
    scores = []
    for sym, sign in drivers.items():
        closes = series[sym].visible(now, 100) if sym in series else None
        score = _move_score(closes, step) if closes else None
        if score is None:
            return None
        scores.append(sign * score)
    return sum(scores) / len(scores)


def _drivers(root: str) -> dict[str, int]:
    """WIN segue Nasdaq e S&P. WDO segue o DXY e anda ao contrário do S&P."""
    return {"NQ=F": 1, "ES=F": 1} if root == "WIN" else {"DX-Y.NYB": 1, "ES=F": -1}


def _outside_h1(m: Market, day: list[Bar], i: int) -> float | None:
    return _memo(m, "h1", day[i], lambda: _outside(m.external_h1, _drivers(m.root), day[i].end, 1))


def _catch_up(m: Market, day: list[Bar], i: int, p: Params, outside: float | None, back: int) -> Signal | None:
    """Lá fora andou forte e o contrato daqui ainda não acompanhou."""
    if outside is None or abs(outside) < p.threshold:
        return None
    up = outside > 0
    unit = _memo(m, "unit", day[i], lambda: _avg_range(day, i))
    moved = (day[i].close - day[max(0, i - back)].close) * (1 if up else -1)
    if unit <= 0 or moved > unit:
        return None
    return _signal(m.root, up, unit, p)


def outside_markets(m: Market, day: list[Bar], i: int, p: Params) -> Signal | None:
    """Nasdaq, S&P e DXY nos últimos 30 min (só há ~60 dias de histórico)."""
    if i < 12:
        return None
    score = _memo(m, "m5", day[i], lambda: _outside(m.external, _drivers(m.root), day[i].end, 6))
    return _catch_up(m, day, i, p, score, 6)


def outside_markets_1h(m: Market, day: list[Bar], i: int, p: Params) -> Signal | None:
    """A mesma ideia com candles de 1 hora, que têm 2 anos de histórico."""
    if i < 12:
        return None
    return _catch_up(m, day, i, p, _outside_h1(m, day, i), 12)


def bitcoin(m: Market, day: list[Bar], i: int, p: Params) -> Signal | None:
    """Bitcoin como termômetro de risco: a favor do WIN, contra o WDO."""
    if i < 12:
        return None
    drivers = {"BTCUSDT": 1 if m.root == "WIN" else -1}
    score = _memo(m, "btc", day[i], lambda: _outside(m.external, drivers, day[i].end, 6))
    return _catch_up(m, day, i, p, score, 6)


# ---------------- fim do dia ----------------


def day_trend(m: Market, day: list[Bar], i: int, p: Params) -> Signal | None:
    """Às 16h, segue a direção do dia se ele andou bastante desde a abertura."""
    if day[i].local != time(15, 55) or i < 60:
        return None
    unit = _memo(m, "unit", day[i], lambda: _avg_range(day, i))
    move = day[i].close - day[0].open
    if unit <= 0 or abs(move) < p.threshold * unit:
        return None
    return _signal(m.root, move > 0, unit, p)


STRATEGIES: dict[str, Callable[[Market, list[Bar], int, Params], Signal | None]] = {
    "rompimento": opening_breakout,
    "falso_rompimento": false_breakout,
    "mercados_fora": outside_markets,
    "mercados_fora_1h": outside_markets_1h,
    "bitcoin": bitcoin,
    "tendencia_dia": day_trend,
}


def _grid(**options) -> list[Params]:
    return [Params(**dict(zip(options, v, strict=True))) for v in itertools.product(*options.values())]


# Ao mudar uma regra ou esta lista, aumente GRID_VERSION: a pesquisa roda de novo.
GRID_VERSION = 1
GRID: dict[str, list[Params]] = {
    "rompimento": _grid(stop=[0.5, 1.0], reward=[1.0, 2.0, 3.0], trend=[False, True]),
    "falso_rompimento": _grid(stop=[0.5, 1.0], reward=[1.0, 2.0]),
    "mercados_fora": _grid(stop=[3.0], reward=[1.5], threshold=[1.5]),
    "mercados_fora_1h": _grid(stop=[3.0, 6.0], reward=[1.5, 3.0], threshold=[1.0, 1.5, 2.0]),
    "bitcoin": _grid(stop=[3.0, 6.0], reward=[1.5, 3.0], threshold=[1.0, 1.5, 2.0]),
    "tendencia_dia": _grid(stop=[3.0, 6.0], reward=[3.0], threshold=[3.0, 6.0]),
}


def evaluate(name: str, p: Params, m: Market, day: list[Bar], i: int) -> Signal | None:
    """Estratégia mais os filtros comuns: horário e agenda de alto impacto."""
    local = day[i].local
    minute = local.hour * 60 + local.minute + 5
    if not FIRST_ENTRY.hour * 60 + FIRST_ENTRY.minute <= minute <= LAST_ENTRY.hour * 60 + LAST_ENTRY.minute:
        return None
    sig = STRATEGIES[name](m, day, i, p)
    return None if sig is None or m.near_event(day[i].end) else sig
