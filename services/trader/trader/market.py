"""Candles de 5 minutos para as estratégias: por pregão, e os mercados de fora."""

from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta, timezone

import psycopg

BRT = timezone(timedelta(hours=-3))  # o Brasil não tem horário de verão desde 2019
M5 = timedelta(minutes=5)
H1 = timedelta(hours=1)

# Só usamos um candle de fora depois deste atraso, no backtest E ao vivo. O Yahoo
# publica futuros com atraso; sem isto o backtest "veria" o que o robô não vê.
DELAY = {"BTCUSDT": timedelta(minutes=5)}
YAHOO_DELAY = timedelta(minutes=15)
EXTERNAL = ("NQ=F", "ES=F", "DX-Y.NYB", "BTCUSDT")


@dataclass(frozen=True, slots=True)
class Bar:
    ts: datetime  # abertura, UTC
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0  # contratos negociados
    span: timedelta = M5  # duração do candle

    @property
    def end(self) -> datetime:
        return self.ts + self.span

    @property
    def local(self) -> time:
        return self.ts.astimezone(BRT).time()


@dataclass
class Series:
    """Fechamentos (M5 ou H1) de um mercado de fora, consultados como o robô os veria."""

    delay: timedelta
    ts: list[datetime] = field(default_factory=list)
    close: list[float] = field(default_factory=list)
    step: timedelta = M5

    def visible(self, now: datetime, n: int) -> list[float] | None:
        """Últimos n fechamentos já publicados em `now`; None se faltam ou estão velhos."""
        k = bisect_right(self.ts, now - self.delay - self.step)
        if k < n or now - self.ts[k - 1] > self.delay + max(
            timedelta(minutes=20), 2 * self.step + timedelta(minutes=15)
        ):
            return None
        return self.close[k - n : k]


@dataclass
class Market:
    root: str
    days: list[list[Bar]]
    external: dict[str, Series]
    events: list[datetime] = field(default_factory=list)  # divulgações de alto impacto
    # O Yahoo só guarda ~60 dias de M5, mas 2 anos de H1: é o que permite testar de verdade.
    external_h1: dict[str, Series] = field(default_factory=dict)
    memo: dict = field(default_factory=dict)  # medidas que não dependem dos parâmetros
    step: timedelta = M5  # duração dos candles em `days`

    def candles(self, minutes: int) -> int:
        """Quantos candles cabem em `minutes`."""
        return minutes * 60 // int(self.step.total_seconds())

    def near_event(self, now: datetime, margin: timedelta = timedelta(minutes=15)) -> bool:
        return any(abs(e - now) <= margin for e in self.events)


def resample(day: list[Bar], step: timedelta) -> list[Bar]:
    """Junta os M5 de um pregão em candles maiores, alinhados ao relógio."""
    groups: dict[datetime, list[Bar]] = {}
    for b in day:
        start = b.ts - (b.ts - b.ts.replace(hour=0, minute=0, second=0, microsecond=0)) % step
        groups.setdefault(start, []).append(b)
    return [
        Bar(
            ts,
            g[0].open,
            max(b.high for b in g),
            min(b.low for b in g),
            g[-1].close,
            sum(b.volume for b in g),
            step,
        )
        for ts, g in groups.items()
    ]


def split_days(bars: list[Bar]) -> list[list[Bar]]:
    days: list[list[Bar]] = []
    for b in bars:
        if not days or days[-1][0].ts.astimezone(BRT).date() != b.ts.astimezone(BRT).date():
            days.append([])
        days[-1].append(b)
    return days


def load(conn: psycopg.Connection, root: str, start: datetime, end: datetime | None = None) -> Market:
    end = end or datetime.now(UTC)
    rows = conn.execute(
        "SELECT ts, open, high, low, close, volume FROM candles WHERE source = 'mt5' AND symbol = %s"
        " AND timeframe = 'M5' AND ts >= %s AND ts < %s ORDER BY ts",
        (f"{root}$", start, end),
    ).fetchall()
    bars = [Bar(r[0].astimezone(UTC), *r[1:]) for r in rows]
    external = {s: Series(DELAY.get(s, YAHOO_DELAY)) for s in EXTERNAL}
    # O Bitcoin é coletado em M1: o fechamento do 5º minuto é o do candle M5.
    ext_rows = conn.execute(
        "SELECT symbol, CASE timeframe WHEN 'M1' THEN ts - INTERVAL '4 minutes' ELSE ts END AS t, close FROM candles"
        " WHERE ts >= %s AND ts < %s AND ("
        "  (source = 'yahoo' AND timeframe = 'M5' AND symbol = ANY(%s))"
        "  OR (source = 'binance' AND symbol = 'BTCUSDT' AND timeframe = 'M1'"
        "      AND extract(minute FROM ts)::int %% 5 = 4)) ORDER BY t",
        (start, end, [s for s in EXTERNAL if s != "BTCUSDT"]),
    )
    for sym, ts, close in ext_rows:
        external[sym].ts.append(ts.astimezone(UTC))
        external[sym].close.append(close)
    external_h1 = {s: Series(YAHOO_DELAY, step=H1) for s in EXTERNAL if s != "BTCUSDT"}
    h1_rows = conn.execute(
        "SELECT symbol, ts, close FROM candles WHERE source = 'yahoo' AND timeframe = 'H1' AND symbol = ANY(%s)"
        " AND ts >= %s AND ts < %s ORDER BY ts",
        (list(external_h1), start - timedelta(days=10), end),  # 100 horas antes do 1º pregão
    )
    for sym, ts, close in h1_rows:
        external_h1[sym].ts.append(ts.astimezone(UTC))
        external_h1[sym].close.append(close)
    events = [
        r[0].astimezone(UTC)
        for r in conn.execute(
            "SELECT DISTINCT ts FROM econ_events WHERE impact = 'High' AND country IN ('BRL', 'USD')"
            " AND ts >= %s AND ts < %s + INTERVAL '1 day'",
            (start, end),
        )
    ]
    conn.commit()
    return Market(root, split_days(bars), external, events, external_h1)
