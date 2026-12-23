"""Estratégias de entrada. Cada uma olha só o que já se sabia no fechamento do
candle `i` do pregão e devolve um Signal ou None. As mesmas funções rodam no
backtest e ao vivo. GRID lista as poucas variações que a pesquisa pode comparar."""

import itertools
import statistics
from bisect import bisect_left, bisect_right
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import datetime, time, timedelta

from .market import BRT, H1, Bar, Market, Series, resample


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
    tp: float  # 0: sem alvo
    trail: float = 0.0  # distância do stop móvel em pontos; 0: stop fixo
    trigger: float = 0.0  # ganho que liga o stop móvel, seguindo o preço; 0: ganho igual a `trail`, por candle


@dataclass(frozen=True)
class Params:
    stop: float  # múltiplo da medida de oscilação da estratégia
    reward: float  # alvo, em múltiplos do stop
    threshold: float = 0.0  # força mínima do movimento
    trend: bool = False  # exige Nasdaq/S&P/DXY (1 h) na mesma direção
    volume: float = 0.0  # volume mínimo do candle, em múltiplos da média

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
    if i < m.candles(60):
        return None
    score = _memo(m, "m5", day[i], lambda: _outside(m.external, _drivers(m.root), day[i].end, 6))
    return _catch_up(m, day, i, p, score, m.candles(30))


def outside_markets_1h(m: Market, day: list[Bar], i: int, p: Params) -> Signal | None:
    """A mesma ideia com candles de 1 hora, que têm 2 anos de histórico."""
    if i < m.candles(60):
        return None
    return _catch_up(m, day, i, p, _outside_h1(m, day, i), m.candles(60))


def bitcoin(m: Market, day: list[Bar], i: int, p: Params) -> Signal | None:
    """Bitcoin como termômetro de risco: a favor do WIN, contra o WDO."""
    if i < m.candles(60):
        return None
    drivers = {"BTCUSDT": 1 if m.root == "WIN" else -1}
    score = _memo(m, "btc", day[i], lambda: _outside(m.external, drivers, day[i].end, 6))
    return _catch_up(m, day, i, p, score, m.candles(30))


# ---------------- fim do dia ----------------


def day_trend(m: Market, day: list[Bar], i: int, p: Params) -> Signal | None:
    """Às 16h, segue a direção do dia se ele andou bastante desde a abertura."""
    if day[i].end.astimezone(BRT).time() != time(16) or i < m.candles(300):
        return None
    unit = _memo(m, "unit", day[i], lambda: _avg_range(day, i))
    move = day[i].close - day[0].open
    if unit <= 0 or abs(move) < p.threshold * unit:
        return None
    return _signal(m.root, move > 0, unit, p)


# ---------------- rompimento de topo e fundo com volume ----------------

CHANNEL = 20  # candles fechados que formam o canal e a média de volume
ATR_BARS = 14
BREAK_MARGIN = {"WIN": 20.0, "WDO": 1.5}  # folga além do topo ou do fundo, em pontos
STRONG_BODY = 0.6  # candle de força: corpo de pelo menos 60% da amplitude
WINDOWS = ((time(9, 15), time(11, 45)), (time(14), time(16, 30)))  # fechamento do candle
DIVERGENT_VOLUME = 2.0  # com Nasdaq ou DXY contra, o rompimento precisa deste volume
MACRO_MIN = 0.5  # movimento de 1 h menor que meio desvio-padrão conta como neutro


@dataclass(frozen=True)
class Verdict:
    """O que o robô decidiu diante de um rompimento, e por quê."""

    side: str
    reason: str
    volume_ratio: float | None  # volume do candle / média dos 20 anteriores
    macro: str  # detalhes: mercados de fora, ou o nível que mexeu no alvo
    signal: Signal | None = None


def _previous(m: Market, day: list[Bar], i: int, n: int) -> list[Bar] | None:
    """Os n candles fechados antes de i, buscando nos pregões anteriores se preciso."""
    out = day[max(0, i - n) : i]
    k = bisect_left(m.days, day[0].ts, key=lambda d: d[0].ts)
    while len(out) < n and k > 0:
        k -= 1
        out = m.days[k][-(n - len(out)) :] + out
    return out if len(out) == n else None


def _channel(m: Market, day: list[Bar], i: int) -> tuple[float, float, float, float] | None:
    """(topo, fundo, volume médio, ATR) dos candles anteriores a i."""
    prev = _previous(m, day, i, CHANNEL)
    if prev is None:
        return None
    pairs = list(zip(prev, prev[1:], strict=False))[-ATR_BARS:]
    ranges = [max(b.high, a.close) - min(b.low, a.close) for a, b in pairs]
    return (
        max(b.high for b in prev),
        min(b.low for b in prev),
        statistics.fmean(b.volume for b in prev),
        statistics.fmean(ranges),
    )


def _macro(m: Market, day: list[Bar], i: int) -> dict[str, float | None]:
    """Movimento da última hora lá fora, em desvios-padrão. None: sem dado, conta como neutro."""
    end = day[i].end
    return {
        "Nasdaq": _outside(m.external_h1, {"NQ=F": 1}, end, 1),
        "DXY": _outside(m.external_h1, {"DX-Y.NYB": 1}, end, 1),
        "Bitcoin": _outside(m.external, {"BTCUSDT": 1}, end, 12),
    }


def _macro_view(root: str, up: bool, scores: dict[str, float | None]) -> dict[str, str]:
    view = {}
    for name, score in scores.items():
        if score is None:
            view[name] = "sem dado"
            continue
        # Nasdaq e Bitcoin em alta favorecem compra de WIN e venda de WDO; o DXY, o contrário.
        favor = score * (-1 if name == "DXY" else 1) * (1 if root == "WIN" else -1) * (1 if up else -1)
        view[name] = "neutro" if abs(score) < MACRO_MIN else "a favor" if favor > 0 else "contra"
    return view


def explain_volume_breakout(m: Market, day: list[Bar], i: int, p: Params) -> Verdict | None:
    """None se o candle não rompeu o canal; senão a decisão com o motivo exato."""
    channel = _memo(m, "channel", day[i], lambda: _channel(m, day, i))
    if channel is None:
        return None
    top, bottom, avg_volume, atr = channel
    bar, margin = day[i], BREAK_MARGIN[m.root]
    body, size = bar.close - bar.open, bar.high - bar.low
    strong = size > 0 and abs(body) >= STRONG_BODY * size
    up = bar.close > top + margin or (bar.close > top and strong and body > 0)
    if not up and not (bar.close < bottom - margin or (bar.close < bottom and strong and body < 0)):
        return None
    ratio = bar.volume / avg_volume if avg_volume > 0 else None
    view = _macro_view(m.root, up, _memo(m, "macro", bar, lambda: _macro(m, day, i)))
    against = [name for name in ("Nasdaq", "DXY") if view[name] == "contra"]
    minimum = max(p.volume, DIVERGENT_VOLUME) if against else p.volume

    def verdict(reason: str, signal: Signal | None = None) -> Verdict:
        macro = ", ".join(f"{k} {v}" for k, v in view.items())
        return Verdict("buy" if up else "sell", reason, ratio, macro, signal)

    closed_at = bar.end.astimezone(BRT).time()
    if not any(a <= closed_at <= b for a, b in WINDOWS):
        return verdict("horário bloqueado")
    if m.near_event(bar.end):
        return verdict("evento de alto impacto")
    if ratio is None:
        return verdict("sem dado de volume")
    if ratio < p.volume:
        return verdict(f"volume baixo (mínimo {p.volume:g}x)")
    if ratio < minimum:
        return verdict(f"{' e '.join(against)} contra: exige volume de {minimum:g}x")
    # stop=0: do outro lado do candle de rompimento; senão, múltiplo do ATR
    unit = p.stop * atr if p.stop else (bar.close - bar.low if up else bar.high - bar.close)
    spec = SPECS[m.root]
    sl = min(max(unit, spec.min_stop), spec.max_stop)
    return verdict("entrada", Signal("buy" if up else "sell", sl, p.reward * sl, trail=sl))


def volume_breakout(m: Market, day: list[Bar], i: int, p: Params) -> Signal | None:
    """Fecha além do topo ou fundo de 20 candles com volume. Stop móvel, sem alvo fixo."""
    v = explain_volume_breakout(m, day, i, p)
    return v.signal if v else None


def trailing_offset(side: str, trail: float, bars: list[Bar]) -> float | None:
    """Onde o stop móvel deve ficar, em pontos a favor da entrada (0 = no preço de entrada).
    `bars` são os candles fechados desde a entrada. None até o ganho chegar ao risco (1:1)."""
    if not bars or trail <= 0:
        return None
    base = bars[0].open
    best = max(b.high for b in bars) - base if side == "buy" else base - min(b.low for b in bars)
    return best - trail if best >= trail else None


STRATEGIES: dict[str, Callable[[Market, list[Bar], int, Params], Signal | None]] = {
    "rompimento": opening_breakout,
    "falso_rompimento": false_breakout,
    "mercados_fora": outside_markets,
    "mercados_fora_1h": outside_markets_1h,
    "bitcoin": bitcoin,
    "tendencia_dia": day_trend,
    "rompimento_volume": volume_breakout,
}

# ---------------- alvo por suporte e resistência (H1) ----------------

SR = "_sr"  # bitcoin_sr é a bitcoin com este ajuste
TRAIL = "_movel"  # mesma entrada e mesmo alvo, com stop móvel
SLOW = "_15m"  # decide no candle de 15 minutos
RULES = "_ema"  # com as regras do M5: filtro de tendência e stop móvel de distância fixa
SLOW_STEP = timedelta(minutes=15)
SR_CANDLES = 60  # candles de 1 hora, cerca de 6 pregões
SR_BUFFER = {"WIN": 60.0, "WDO": 2.0}  # sai antes do nível, em pontos
SR_MIN_RISK = 0.8  # nível mais perto que isto vezes o stop: não entra


def base_name(name: str) -> str:
    """bitcoin_sr, bitcoin_movel, bitcoin_15m e bitcoin_15m_ema são versões da bitcoin."""
    for suffix in (RULES, SR, TRAIL, SLOW):
        name = name.removesuffix(suffix)
    return name


def same_params_as(name: str) -> str | None:
    """A estratégia cuja variação esta versão reaproveita, para a comparação ser justa.
    None se ela tem a própria escolha: as originais e as de 15 minutos, que têm outra escala."""
    for suffix in (RULES, SR, TRAIL):
        if name.endswith(suffix):
            return name.removesuffix(suffix)
    return None


def _hourly(days: list[list[Bar]]) -> tuple[list[datetime], list[tuple[float, float]]]:
    """(fechamentos, (máxima, mínima)) dos candles de 1 hora da série contínua, montados
    com os M5: ao vivo o H1 pronto chega ao banco depois do M5 que gera o sinal."""
    ends: list[datetime] = []
    ranges: list[tuple[float, float]] = []
    for day in days:
        for b in day:
            end = b.ts.replace(minute=0, second=0, microsecond=0) + H1
            if ends and ends[-1] == end:
                ranges[-1] = (max(ranges[-1][0], b.high), min(ranges[-1][1], b.low))
            else:
                ends.append(end)
                ranges.append((b.high, b.low))
    return ends, ranges


def price_levels(m: Market, now: datetime) -> tuple[list[float], list[float]]:
    """(resistências, suportes): topos e fundos entre os últimos 60 candles de 1 hora já
    fechados. O vizinho seguinte também precisa ter fechado, senão seria ver o futuro."""
    key = ("hourly", len(m.days), m.days[-1][-1].ts)
    if key not in m.memo:
        m.memo[key] = _hourly(m.days)
    ends, ranges = m.memo[key]
    k = bisect_right(ends, now)
    part = ranges[max(0, k - SR_CANDLES) : k]
    trios = list(zip(part, part[1:], part[2:], strict=False))
    highs = [b[0] for a, b, c in trios if b[0] > a[0] and b[0] > c[0]]
    lows = [b[1] for a, b, c in trios if b[1] < a[1] and b[1] < c[1]]
    return highs, lows


def adjust_target(m: Market, price: float, now: datetime, sig: Signal) -> tuple[Signal | None, str]:
    """Puxa o alvo para antes do nível mais próximo. None se o nível está colado na entrada.
    Trabalha com distâncias: a ordem sai no contrato vigente, a análise é na série contínua."""
    highs, lows = price_levels(m, now)
    if sig.side == "buy":
        kind, ahead = "resistência", [x - price for x in highs if x > price]
    else:
        kind, ahead = "suporte", [price - x for x in lows if x < price]
    if not ahead:
        return sig, f"sem {kind} à frente"
    distance = min(ahead)
    text = f"{kind} a {distance:g} pontos"
    if distance < SR_MIN_RISK * sig.sl:
        return None, f"{text}, colado(a) para um stop de {sig.sl:.0f}"
    target = distance - SR_BUFFER[m.root]
    if target >= sig.tp:
        return sig, f"{text}, alvo mantido"
    return replace(sig, tp=target), f"{text}, alvo de {sig.tp:.0f} para {target:.0f}"


def _with_levels(base: str):
    def explain(m: Market, day: list[Bar], i: int, p: Params) -> Verdict | None:
        sig = evaluate(base, p, m, day, i)
        if sig is None:
            return None
        adjusted, note = adjust_target(m, day[i].close, day[i].end, sig)
        reason = "entrada" if adjusted else f"não entrou: {note}"
        return Verdict(sig.side, reason, None, note, adjusted)

    def strategy(m: Market, day: list[Bar], i: int, p: Params) -> Signal | None:
        v = explain(m, day, i, p)
        return v.signal if v else None

    return strategy, explain


# ---------------- stop móvel e candles de 15 minutos ----------------


def _with_trail(base: str):
    def strategy(m: Market, day: list[Bar], i: int, p: Params) -> Signal | None:
        sig = evaluate(base, p, m, day, i)
        return sig and replace(sig, trail=sig.sl)

    return strategy


def _slow_market(m: Market) -> tuple[Market, dict[datetime, tuple[int, int]]]:
    """O mesmo mercado em candles de 15 min, e onde está o candle que fecha em cada instante."""
    key = ("slow", len(m.days), m.days[-1][-1].ts)
    if key not in m.memo:
        slow = replace(m, days=[resample(d, SLOW_STEP) for d in m.days], memo={}, step=SLOW_STEP)
        where = {b.end: (d, j) for d, day in enumerate(slow.days) for j, b in enumerate(day)}
        m.memo[key] = (slow, where)
    return m.memo[key]


def _on_slow(m: Market, day: list[Bar], i: int, run):
    """Chama `run` com o candle de 15 min que acaba de fechar; None no meio de um. A ordem, o
    stop e o stop móvel continuam nos candles de 5 min."""
    slow, where = _slow_market(m)
    found = where.get(day[i].end)
    return run(slow, slow.days[found[0]], found[1]) if found else None


def _with_slow(base: str):
    def strategy(m: Market, day: list[Bar], i: int, p: Params) -> Signal | None:
        return _on_slow(m, day, i, lambda slow, d, j: evaluate(base, p, slow, d, j))

    def explain(m: Market, day: list[Bar], i: int, p: Params) -> Verdict | None:
        return _on_slow(m, day, i, lambda slow, d, j: EXPLAINED[base](slow, d, j, p))

    return strategy, explain


# ---------------- regras do M5: tendência e stop móvel ----------------

EMA_FAST, EMA_SLOW = 21, 50
EMA_BARS, EMA_MIN_BARS = 100, 60  # candles M5 usados na conta, e o mínimo para haver tendência
TRAIL_TRIGGER = {"WIN": 300.0, "WDO": 6.0}  # ganho, em pontos, que liga o stop móvel
TRAIL_DISTANCE = {"WIN": 250.0, "WDO": 4.0}  # nunca maior que o gatilho: o stop não fica pior que a entrada
TREND_SIDE = {"alta": "buy", "baixa": "sell", "neutra": None}


def _ema(values: list[float], span: int) -> float:
    k, out = 2 / (span + 1), values[0]
    for v in values[1:]:
        out += k * (v - out)
    return out


def _trend(m: Market, day: list[Bar], i: int) -> str:
    closes = [b.close for b in day[max(0, i + 1 - EMA_BARS) : i + 1]]
    d = bisect_left(m.days, day[0].ts, key=lambda x: x[0].ts)
    while len(closes) < EMA_BARS and d > 0:
        d -= 1
        closes = [b.close for b in m.days[d][-(EMA_BARS - len(closes)) :]] + closes
    if len(closes) < EMA_MIN_BARS:
        return "neutra"
    fast, slow = _ema(closes, EMA_FAST), _ema(closes, EMA_SLOW)
    if closes[-1] > slow and fast > slow:
        return "alta"
    if closes[-1] < slow and fast < slow:
        return "baixa"
    return "neutra"


def trend(m: Market, day: list[Bar], i: int) -> str:
    """alta, baixa ou neutra, pelas médias de 21 e 50 dos candles M5 fechados até i."""
    return _memo(m, "trend", day[i], lambda: _trend(m, day, i))


def apply_rules(m: Market, day: list[Bar], i: int, sig: Signal) -> tuple[Signal | None, str]:
    """Só compra na alta e só vende na baixa. O stop inicial e o alvo são os da estratégia; o
    stop móvel passa a ser o das regras."""
    now = trend(m, day, i)
    if TREND_SIDE[now] != sig.side:
        return None, f"tendência {now} no M5: não {'compra' if sig.side == 'buy' else 'vende'}"
    return replace(sig, trail=TRAIL_DISTANCE[m.root], trigger=TRAIL_TRIGGER[m.root]), "entrada"


def rules_offset(root: str, gain: float) -> float | None:
    """Onde o stop das regras fica, em pontos a favor da entrada, com este ganho no momento."""
    return gain - TRAIL_DISTANCE[root] if gain >= TRAIL_TRIGGER[root] else None


def _with_rules(base: str):
    def strategy(m: Market, day: list[Bar], i: int, p: Params) -> Signal | None:
        sig = evaluate(base, p, m, day, i)
        return sig and apply_rules(m, day, i, sig)[0]

    def explain(m: Market, day: list[Bar], i: int, p: Params) -> Verdict | None:
        v = EXPLAINED[base](m, day, i, p)
        if v is None or v.signal is None:
            return v
        sig, reason = apply_rules(m, day, i, v.signal)
        return replace(v, signal=sig, reason=reason)

    return strategy, explain


# Estratégias que registram cada decisão (tabela bot_decisions). Cuidam do próprio
# horário e da agenda, para poder dizer que foi esse o motivo da recusa.
EXPLAINED: dict[str, Callable[[Market, list[Bar], int, Params], Verdict | None]] = {
    "rompimento_volume": explain_volume_breakout,
}


def _grid(**options) -> list[Params]:
    return [Params(**dict(zip(options, v, strict=True))) for v in itertools.product(*options.values())]


# Ao mudar uma regra ou as variações de uma estratégia que já existe, aumente GRID_VERSION:
# a pesquisa roda de novo. Estratégia nova é pesquisada sozinha na primeira vez.
GRID_VERSION = 1
GRID: dict[str, list[Params]] = {
    "rompimento": _grid(stop=[0.5, 1.0], reward=[1.0, 2.0, 3.0], trend=[False, True]),
    "falso_rompimento": _grid(stop=[0.5, 1.0], reward=[1.0, 2.0]),
    "mercados_fora": _grid(stop=[3.0], reward=[1.5], threshold=[1.5]),
    "mercados_fora_1h": _grid(stop=[3.0, 6.0], reward=[1.5, 3.0], threshold=[1.0, 1.5, 2.0]),
    "bitcoin": _grid(stop=[3.0, 6.0], reward=[1.5, 3.0], threshold=[1.0, 1.5, 2.0]),
    "tendencia_dia": _grid(stop=[3.0, 6.0], reward=[3.0], threshold=[3.0, 6.0]),
    "rompimento_volume": _grid(stop=[0.0, 1.5], reward=[0.0], volume=[1.3, 1.5]),
}

# Toda estratégia de alvo fixo ganha uma versão _sr, com as mesmas variações.
for _name in [n for n, options in GRID.items() if all(p.reward > 0 for p in options)]:
    STRATEGIES[_name + SR], EXPLAINED[_name + SR] = _with_levels(_name)
    GRID[_name + SR] = GRID[_name]
for _name in ("bitcoin", "mercados_fora_1h"):
    STRATEGIES[_name + TRAIL] = _with_trail(_name)
    GRID[_name + TRAIL] = GRID[_name]
for _name in ("bitcoin", "mercados_fora_1h", "rompimento_volume"):
    STRATEGIES[_name + SLOW], _explain = _with_slow(_name)
    GRID[_name + SLOW] = GRID[_name]
    if _name in EXPLAINED:
        EXPLAINED[_name + SLOW] = _explain
# As _ema medem no backtest o efeito das regras do M5, que ao vivo valem para todas.
for _name in [n for n in GRID if not n.endswith((SR, TRAIL))]:
    STRATEGIES[_name + RULES], _explain = _with_rules(_name)
    GRID[_name + RULES] = GRID[_name]
    if _name in EXPLAINED:
        EXPLAINED[_name + RULES] = _explain


def evaluate(name: str, p: Params, m: Market, day: list[Bar], i: int) -> Signal | None:
    """Estratégia mais os filtros comuns: horário e agenda de alto impacto."""
    if name in EXPLAINED:
        return STRATEGIES[name](m, day, i, p)
    if not FIRST_ENTRY <= day[i].end.astimezone(BRT).time() <= LAST_ENTRY:
        return None
    sig = STRATEGIES[name](m, day, i, p)
    return None if sig is None or m.near_event(day[i].end) else sig
