"""Yahoo Finance via yfinance: NQ=F, DX-Y.NYB, ^TNX.

Dados atrasados e com limites de histórico intraday (1m: ~30 dias, em janelas
de 7 dias; 5m/15m: 60 dias; 1h: 730 dias). Serve para estudo; o plano troca
por uma API paga antes da operação.
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pandas as pd

from trbot_core.models import Candle, Timeframe

INTERVALS = {Timeframe.M1: "1m", Timeframe.M5: "5m", Timeframe.M15: "15m", Timeframe.H1: "60m", Timeframe.D1: "1d"}
LOOKBACK = {
    Timeframe.M1: timedelta(days=29),
    Timeframe.M5: timedelta(days=59),
    Timeframe.M15: timedelta(days=59),
    Timeframe.H1: timedelta(days=729),
}
# Tamanho máximo de cada pedido ao Yahoo
WINDOW = {Timeframe.M1: timedelta(days=7)}


def frame_to_candles(df: pd.DataFrame, symbol: str, timeframe: Timeframe, source: str = "yahoo") -> list[Candle]:
    if df is None or df.empty:
        return []
    if isinstance(df.columns, pd.MultiIndex):
        df = df.droplevel(1, axis=1) if df.columns.nlevels > 1 else df
    idx = df.index
    idx = idx.tz_localize(UTC) if idx.tz is None else idx.tz_convert(UTC)
    out = []
    for ts, row in zip(idx, df.itertuples(index=False), strict=True):
        r = row._asdict()
        if pd.isna(r.get("Open")) or pd.isna(r.get("Close")):
            continue
        out.append(
            Candle(
                source=source,
                symbol=symbol,
                timeframe=timeframe,
                ts=ts.to_pydatetime(),
                open=float(r["Open"]),
                high=float(r["High"]),
                low=float(r["Low"]),
                close=float(r["Close"]),
                volume=float(r.get("Volume") or 0),
            )
        )
    return out


class YahooSource:
    name = "yahoo"

    def __init__(self, download=None):
        if download is None:
            import yfinance as yf

            download = yf.download
        self._download = download

    def max_lookback(self, timeframe: Timeframe) -> timedelta | None:
        return LOOKBACK.get(timeframe)

    def fetch(self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime) -> Iterator[Candle]:
        window = WINDOW.get(timeframe, end - start)
        cur = start
        while cur < end:
            stop = min(cur + window, end)
            df = self._download(
                symbol,
                start=cur,
                end=stop,
                interval=INTERVALS[timeframe],
                progress=False,
                auto_adjust=False,
                multi_level_index=False,
            )
            for c in frame_to_candles(df, symbol, timeframe, self.name):
                if start <= c.ts < end:
                    yield c
            cur = stop
