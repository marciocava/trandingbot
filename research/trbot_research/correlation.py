"""Estudo de correlação da Fase 1: WIN x NQ, WIN x BTC, WDO x DXY.

Mede, antes de virar regra:
- correlação dos retornos de 1 e 5 min por janela de horário do pregão;
- correlação com defasagem (lead-lag) de 1 a 15 barras;
- estabilidade mês a mês.

Retornos que atravessam a noite (ou um buraco no pregão) são descartados; isso
também elimina os saltos de rolagem da série contínua WIN$/WDO$, que acontecem
entre um pregão e o seguinte.
"""

from dataclasses import dataclass
from datetime import time

import numpy as np
import pandas as pd

LOCAL_TZ = "America/Sao_Paulo"
US_TZ = "America/New_York"

# Janelas do pregão de WIN/WDO em horário de Brasília
SESSION_WINDOWS: list[tuple[str, time, time]] = [
    ("09:00-10:30", time(9, 0), time(10, 30)),
    ("10:30-12:00", time(10, 30), time(12, 0)),
    ("12:00-14:00", time(12, 0), time(14, 0)),
    ("14:00-16:00", time(14, 0), time(16, 0)),
    ("16:00-18:30", time(16, 0), time(18, 30)),
]


@dataclass(frozen=True)
class Pair:
    target: str  # coluna do ativo brasileiro (ex. "WIN$")
    driver: str  # coluna do ativo externo (ex. "NQ=F")


def intraday_returns(closes: pd.DataFrame, minutes: int) -> pd.DataFrame:
    """Log-retornos em grade regular de `minutes`, NaN onde não há retorno intradiário válido.

    `closes`: índice de horários UTC (tz-aware), uma coluna de fechamento por ativo.
    """
    if closes.index.tz is None:
        raise ValueError("índice precisa ter fuso")
    rule = f"{minutes}min"
    out = {}
    for col in closes.columns:
        s = closes[col].dropna()
        if s.empty:
            out[col] = pd.Series(dtype=float)
            continue
        s = s.resample(rule, label="left", closed="left").last()
        ret = np.log(s).diff()
        # retorno válido só se a barra anterior existe e é do mesmo dia (Brasília)
        local_day = pd.Series(s.index.tz_convert(LOCAL_TZ).date, index=s.index)
        ret = ret.where(s.shift(1).notna() & (local_day == local_day.shift(1)))
        out[col] = ret
    return pd.DataFrame(out)


def _corr(a: pd.Series, b: pd.Series, min_obs: int = 30) -> tuple[float, int]:
    df = pd.concat([a, b], axis=1).dropna()
    n = len(df)
    if n < min_obs:
        return float("nan"), n
    return float(df.iloc[:, 0].corr(df.iloc[:, 1])), n


def lead_lag(returns: pd.DataFrame, pair: Pair, max_lag: int = 15) -> pd.DataFrame:
    """corr(target_t, driver_{t-k}) para k em [-max_lag, max_lag].

    k > 0: o driver se move ANTES do alvo (antecipa). k < 0: o driver vem depois.
    """
    rows = []
    a = returns[pair.target]
    for k in range(-max_lag, max_lag + 1):
        c, n = _corr(a, returns[pair.driver].shift(k))
        rows.append({"lag": k, "corr": c, "n": n})
    return pd.DataFrame(rows).set_index("lag")


def by_session_window(returns: pd.DataFrame, pair: Pair) -> pd.DataFrame:
    local = returns.index.tz_convert(LOCAL_TZ)
    us = returns.index.tz_convert(US_TZ)
    us_open = (us.time >= time(9, 30)) & (us.time < time(16, 0))
    rows = []
    for name, start, end in SESSION_WINDOWS:
        in_win = (local.time >= start) & (local.time < end)
        sub = returns[in_win]
        c, n = _corr(sub[pair.target], sub[pair.driver])
        c_us, n_us = _corr(returns[in_win & us_open][pair.target], returns[in_win & us_open][pair.driver])
        rows.append({"janela": name, "corr": c, "n": n, "corr_eua_aberto": c_us, "n_eua_aberto": n_us})
    return pd.DataFrame(rows).set_index("janela")


def monthly(returns: pd.DataFrame, pair: Pair) -> pd.DataFrame:
    rows = []
    local = returns.tz_convert(LOCAL_TZ)
    for period, sub in local.groupby(local.index.tz_localize(None).to_period("M")):
        c, n = _corr(sub[pair.target], sub[pair.driver])
        rows.append({"mes": str(period), "corr": c, "n": n})
    return pd.DataFrame(rows).set_index("mes") if rows else pd.DataFrame(columns=["corr", "n"])


def rolling(returns: pd.DataFrame, pair: Pair, window: int = 120) -> pd.Series:
    df = returns[[pair.target, pair.driver]].dropna()
    return df[pair.target].rolling(window).corr(df[pair.driver])


def stability_summary(month_table: pd.DataFrame) -> dict:
    c = month_table["corr"].dropna()
    if c.empty:
        return {"meses": 0}
    sign = np.sign(c.median())
    return {
        "meses": int(len(c)),
        "mediana": float(c.median()),
        "min": float(c.min()),
        "max": float(c.max()),
        "meses_mesmo_sinal_pct": float((np.sign(c) == sign).mean() * 100),
    }


def run_study(closes: pd.DataFrame, pairs: list[Pair], minutes: tuple[int, ...] = (1, 5), max_lag: int = 15) -> dict:
    """Devolve {(minutos, alvo, driver): {"janelas", "lead_lag", "mensal", "estabilidade"}}."""
    result = {}
    for m in minutes:
        r = intraday_returns(closes, m)
        for p in pairs:
            if p.target not in r or p.driver not in r:
                continue
            month_t = monthly(r, p)
            result[(m, p.target, p.driver)] = {
                "janelas": by_session_window(r, p),
                "lead_lag": lead_lag(r, p, max_lag),
                "mensal": month_t,
                "estabilidade": stability_summary(month_t),
            }
    return result
