import numpy as np
import pandas as pd

from trbot_research.correlation import Pair, intraday_returns, lead_lag, run_study


def _session_index(days=40):
    idx = []
    for d in pd.bdate_range("2026-01-05", periods=days):
        # pregão das 09:00 às 18:00 em Brasília = 12:00 às 21:00 UTC
        idx.append(pd.date_range(d + pd.Timedelta(hours=12), periods=540, freq="1min", tz="UTC"))
    return idx[0].append(idx[1:])


def test_driver_leading_by_two_minutes_is_detected():
    rng = np.random.default_rng(0)
    idx = _session_index()
    driver_ret = rng.normal(0, 0.001, len(idx))
    target_ret = 0.8 * np.roll(driver_ret, 2) + rng.normal(0, 0.0005, len(idx))
    closes = pd.DataFrame(
        {"NQ=F": 20000 * np.exp(np.cumsum(driver_ret)), "WIN$": 130000 * np.exp(np.cumsum(target_ret))}, index=idx
    )
    r = intraday_returns(closes, 1)
    ll = lead_lag(r, Pair("WIN$", "NQ=F"), 15)
    assert ll["corr"].idxmax() == 2
    assert ll.loc[2, "corr"] > 0.7

    res = run_study(closes, [Pair("WIN$", "NQ=F")], minutes=(1, 5))
    assert set(res) == {(1, "WIN$", "NQ=F"), (5, "WIN$", "NQ=F")}
    assert res[(1, "WIN$", "NQ=F")]["estabilidade"]["meses"] == 2
    assert len(res[(1, "WIN$", "NQ=F")]["janelas"]) == 5


def test_overnight_and_roll_gaps_are_dropped():
    idx = _session_index(2)
    closes = pd.DataFrame({"WIN$": np.r_[np.full(540, 100.0), np.full(540, 200.0)]}, index=idx)  # salto de rolagem
    r = intraday_returns(closes, 1)["WIN$"].dropna()
    assert (r.abs() < 1e-12).all()
    assert len(r) == 2 * 539
