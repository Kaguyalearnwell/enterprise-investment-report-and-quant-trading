"""v2-3 signal diagnostic helpers. MOCK DATA: hand-written quarters, prices and panels."""
import math

import numpy as np
import pandas as pd
import pytest

from backend.v2.signal_diag import (
    add_excess,
    decile_stats,
    forward_return,
    industry_group,
    long_horizon,
    member_excess,
    tercile_grid,
)


def test_industry_groups_use_fixed_keywords():
    assert industry_group("航運業") == "cyclical" and industry_group("鋼鐵工業") == "cyclical"
    assert industry_group("建材營造") == "construction"
    assert industry_group("半導體業") == "other" and industry_group("光電業") == "other"   # never re-labelled
    assert industry_group(None) == "other" and industry_group(float("nan")) == "other"


def quarters(n, ni=10.0, eq=100.0, start="2013-03-31"):
    idx = pd.period_range(start[:7], periods=n, freq="Q").to_timestamp(how="end").strftime("%Y-%m-%d")
    return pd.DataFrame({"q_EquityAttributableToOwnersOfParent": ni, "b_EquityAttributableToOwnersOfParent": eq,
                         "q_Revenue": 100.0, "q_OperatingIncome": 20.0}, index=idx)


def test_long_horizon_annual_roe_and_peak_gap():
    q = quarters(12)
    q.iloc[-4:, 0] = 20.0                                       # latest year doubles its profit
    r = long_horizon(q)
    assert r["roe_avg_3y"] == pytest.approx((0.8 + 0.4 + 0.4) / 3)
    assert r["roe_min_3y"] == pytest.approx(0.4)
    assert r["roe_peak_gap"] == pytest.approx(0.8 - 0.4)
    assert r["opm_3y"] == pytest.approx(0.2)
    assert r["roe_stability_12q"] > 0
    assert math.isnan(r["roe_avg_5y"])                          # needs 20 quarters


def test_long_horizon_needs_consecutive_quarters():
    q = quarters(21).drop(index=quarters(21).index[-6])         # one missing quarter inside the last 20
    r = long_horizon(q)
    assert math.isnan(r["roe_avg_5y"])
    assert not math.isnan(long_horizon(quarters(20))["roe_avg_5y"])
    assert all(math.isnan(v) for v in long_horizon(quarters(11)).values())


def test_forward_return_open_to_open_and_fallbacks():
    adj = pd.DataFrame({"adj_open": [10.0, 11.0, 12.0, np.nan], "adj_close": [10.5, 11.5, 12.5, np.nan]},
                       index=["d1", "d2", "d3", "d4"])
    assert forward_return(adj, "d1", "d3", "d4") == pytest.approx(0.2)
    assert forward_return(adj, "d1", "d4", "d4") == pytest.approx(12.5 / 10 - 1)   # no open on exit: last close before
    assert forward_return(adj, "d1", None, "d2") == pytest.approx(11.5 / 10 - 1)   # truncated at the IS end
    assert forward_return(adj, "d1", "d9", "d9") == pytest.approx(12.5 / 10 - 1)   # delisted before exit
    assert math.isnan(forward_return(adj, "d0", "d3", "d4")) and math.isnan(forward_return(None, "d1", "d3", "d4"))


def panel(signal_strength, n_dates=12, n=100, seed=0):
    rng = np.random.default_rng(seed)
    rows = []
    for k in range(n_dates):
        x = rng.normal(size=n)
        rows.append(pd.DataFrame({"date": f"2020-{k + 1:02d}-01", "sig": x,
                                  "ret": signal_strength * x + rng.normal(scale=1.0, size=n)}))
    return add_excess(pd.concat(rows, ignore_index=True), "ret", "x")


def test_decile_stats_detects_monotonic_positive_and_negative():
    pos = decile_stats(panel(1.0), "sig", "x")
    assert pos["n_dates"] == 12 and pos["ic_mean"] > 0.5 and pos["monotonic_positive"]
    assert pos["deciles"][-1] > pos["deciles"][0] and pos["monotonic_rho"] > 0.9
    neg = decile_stats(panel(-1.0), "sig", "x")
    assert neg["ic_mean"] < -0.5 and not neg["monotonic_positive"] and neg["spread"] < 0
    noise = decile_stats(panel(0.0), "sig", "x")
    assert not noise["monotonic_positive"]
    assert decile_stats(panel(1.0, n=40), "sig", "x")["n_dates"] == 0          # below min_n


def test_excess_member_and_grid():
    p = panel(1.0)
    assert p.groupby("date")["x"].mean().abs().max() < 1e-12
    top = member_excess(p, p["sig"] > 1.0, "x")
    assert top["n_dates"] == 12 and top["mean"] > 0 and top["t"] > 2
    p["sig2"] = np.random.default_rng(1).normal(size=len(p))
    g = tercile_grid(p, "sig", "sig2", "x")
    assert len(g) == 3 and all(len(r) == 3 for r in g)
    assert np.mean(g[2]) > np.mean(g[0])                        # high `sig` tercile beats low
