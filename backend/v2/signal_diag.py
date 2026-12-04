"""v2-3 signal diagnostic helpers (read-only, In-Sample only; docs/v2_3_report.md §4 option A).

Pure functions used by scripts/v2_3_signal_diagnostic.py. Nothing here changes a rule of the locked v2-3 engine;
the diagnostic only explains why the pre-registered funnel failed.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from backend.research.financial_metrics import consecutive

# Industry groups, fixed BEFORE looking at the official classification of the 70 holdings (keyword match on
# security_master.industry_category). Memory makers sit in 半導體業 and panel makers in 光電業; the official
# classification cannot separate them, so those two industries are reported on their own, never re-labelled.
STRONG_CYCLICAL = ("航運", "鋼鐵", "塑膠", "化學", "橡膠", "水泥", "玻璃陶瓷", "造紙", "油電燃氣")
CONSTRUCTION = ("建材營造", "營建", "營造")
LONG_KEYS = ("roe_avg_3y", "roe_min_3y", "roe_peak_gap", "roe_stability_12q", "opm_3y", "roe_avg_5y")

# Pre-declared reading rule for "monotonic positive" (written before the run):
#   IC t >= 2, top-minus-bottom decile t >= 2 and Spearman(decile, mean return) >= 0.8.
MONO_IC_T, MONO_SPREAD_T, MONO_RHO = 2.0, 2.0, 0.8


def industry_group(industry: str | None) -> str:
    s = industry if isinstance(industry, str) else ""
    if any(k in s for k in CONSTRUCTION):
        return "construction"
    if any(k in s for k in STRONG_CYCLICAL):
        return "cyclical"
    return "other"


def _finite(*xs) -> bool:
    return all(x is not None and isinstance(x, (int, float, np.floating)) and math.isfinite(x) for x in xs)


def long_horizon(q: pd.DataFrame) -> dict:
    """Multi-year profitability from point-in-time quarterly rows (already restricted to what was available).

    Annual ROE of year k (k = 0 latest) = parent net income over the 4 quarters ending 4k quarters before the
    latest one, divided by parent equity at the end of that window. Needs 12 (3y) / 20 (5y) consecutive quarters.
      roe_avg_3y, roe_min_3y   mean / minimum of the last 3 annual ROEs
      roe_peak_gap             ROE year 0 minus the mean of years 1-2 (> 0: profits above their recent norm)
      roe_stability_12q        mean / std of the last 12 annualised quarterly ROEs
      opm_3y                   operating income / revenue over the last 12 quarters
      roe_avg_5y               mean of the last 5 annual ROEs
    """
    out = dict.fromkeys(LONG_KEYS, math.nan)
    if q is None or len(q) < 12:
        return out
    ni, eq = q["q_EquityAttributableToOwnersOfParent"], q["b_EquityAttributableToOwnersOfParent"]
    rev, oi = q["q_Revenue"], q["q_OperatingIncome"]

    def annual(k: int) -> float:
        end = len(q) - 4 * k
        if end - 4 < 0:
            return math.nan
        w, e = ni.iloc[end - 4:end], eq.iloc[end - 1]
        return float(w.sum() / e) if w.notna().all() and _finite(e) and e > 0 else math.nan

    if consecutive(list(q.index[-12:])):
        y = [annual(k) for k in range(3)]
        if _finite(*y):
            out["roe_avg_3y"], out["roe_min_3y"] = float(np.mean(y)), float(min(y))
            out["roe_peak_gap"] = float(y[0] - np.mean(y[1:]))
        n12, e12 = ni.iloc[-12:], eq.iloc[-12:]
        if n12.notna().all() and e12.notna().all() and (e12 > 0).all():
            qr = 4 * n12 / e12
            sd = float(qr.std(ddof=1))
            if sd > 0:
                out["roe_stability_12q"] = float(qr.mean() / sd)
        r12, o12 = rev.iloc[-12:], oi.iloc[-12:]
        if r12.notna().all() and o12.notna().all() and r12.sum() > 0:
            out["opm_3y"] = float(o12.sum() / r12.sum())
    if len(q) >= 20 and consecutive(list(q.index[-20:])):
        y5 = [annual(k) for k in range(5)]
        if _finite(*y5):
            out["roe_avg_5y"] = float(np.mean(y5))
    return out


def forward_return(adj: pd.DataFrame | None, entry: str, exit_: str | None, last_day: str) -> float:
    """Adjusted open of `entry` -> adjusted open of `exit_`.

    No open on `exit_` (suspended / delisted) or no `exit_` (the last cohort, truncated at the In-Sample end):
    the last adjusted close before `exit_` (or on/before `last_day`), as the engine exits a delisting at its last price.
    `adj`: index = date (sorted), columns adj_open, adj_close. NaN if there is no open on the entry day.
    """
    if adj is None or entry not in adj.index:
        return math.nan
    o = adj.at[entry, "adj_open"]
    if not _finite(o) or o <= 0:
        return math.nan
    if exit_ is not None and exit_ in adj.index and _finite(adj.at[exit_, "adj_open"]) and adj.at[exit_, "adj_open"] > 0:
        return float(adj.at[exit_, "adj_open"] / o - 1)
    c = adj["adj_close"]
    c = c[(c.index >= entry) & ((c.index < exit_) if exit_ is not None else (c.index <= last_day))].dropna()
    return float(c.iloc[-1] / o - 1) if len(c) and c.iloc[-1] > 0 else math.nan


def _spearman(a: pd.Series, b: pd.Series) -> float:
    ra, rb = a.rank(), b.rank()
    if ra.std() == 0 or rb.std() == 0:
        return math.nan
    return float(np.corrcoef(ra, rb)[0, 1])


def _t(x) -> float:
    x = np.asarray([v for v in x if _finite(v)], float)
    if len(x) < 2 or x.std(ddof=1) == 0:
        return math.nan
    return float(x.mean() / (x.std(ddof=1) / math.sqrt(len(x))))


def decile_stats(p: pd.DataFrame, signal: str, ret: str, min_n: int = 50) -> dict:
    """Per decision date: Spearman rank IC and 10 equal-count groups (D10 = highest signal). Dates with fewer than
    `min_n` usable stocks are skipped. Averages are equal-weighted across dates."""
    ics, dec_rows, spreads, ns = [], [], [], []
    for _, g in p.groupby("date"):
        s = g[[signal, ret]].dropna()
        s = s[np.isfinite(s[signal]) & np.isfinite(s[ret])]
        if len(s) < min_n:
            continue
        ics.append(_spearman(s[signal], s[ret]))
        dec = pd.qcut(s[signal].rank(method="first"), 10, labels=range(1, 11))
        m = s.groupby(dec, observed=False)[ret].mean()
        dec_rows.append(m.values)
        spreads.append(m.iloc[-1] - m.iloc[0])
        ns.append(len(s))
    if not ics:
        return {"n_dates": 0}
    deciles = np.nanmean(np.vstack(dec_rows), axis=0)
    rho = _spearman(pd.Series(range(1, 11), dtype=float), pd.Series(deciles))
    r = {"n_dates": len(ics), "avg_n": float(np.mean(ns)), "ic_mean": float(np.nanmean(ics)), "ic_t": _t(ics),
         "ic_positive": float(np.mean([x > 0 for x in ics if _finite(x)])), "deciles": [float(x) for x in deciles],
         "spread": float(np.mean(spreads)), "spread_t": _t(spreads), "monotonic_rho": rho}
    r["monotonic_positive"] = bool(_finite(r["ic_t"], r["spread_t"], rho) and r["ic_t"] >= MONO_IC_T
                                   and r["spread_t"] >= MONO_SPREAD_T and rho >= MONO_RHO)
    return r


def member_excess(p: pd.DataFrame, mask: pd.Series, ret: str) -> dict:
    """Per date: mean `ret` of the members (mask True); then the average and t across dates."""
    per = p[mask].groupby("date")[ret].mean().dropna()
    return {"n_dates": int(len(per)), "avg_members": float(p[mask].groupby("date").size().mean()) if mask.any() else 0.0,
            "mean": float(per.mean()) if len(per) else math.nan, "t": _t(per.values)}


def tercile_grid(p: pd.DataFrame, a: str, b: str, ret: str, min_n: int = 30) -> list[list[float]]:
    """3x3 mean of per-date cell means: rows = terciles of `a` (1 low .. 3 high), columns = terciles of `b`."""
    cells: dict[tuple[int, int], list[float]] = {}
    for _, g in p.groupby("date"):
        s = g[[a, b, ret]].dropna()
        if len(s) < min_n:
            continue
        ta = pd.qcut(s[a].rank(method="first"), 3, labels=[1, 2, 3])
        tb = pd.qcut(s[b].rank(method="first"), 3, labels=[1, 2, 3])
        for (i, j), v in s.groupby([ta, tb], observed=True)[ret].mean().items():
            cells.setdefault((int(i), int(j)), []).append(float(v))
    return [[float(np.mean(cells[(i, j)])) if cells.get((i, j)) else math.nan for j in (1, 2, 3)] for i in (1, 2, 3)]


def add_excess(p: pd.DataFrame, ret: str, out: str) -> pd.DataFrame:
    """`out` = `ret` minus the equal-weight mean of `ret` over the same decision date's rows."""
    p = p.copy()
    p[out] = p[ret] - p.groupby("date")[ret].transform("mean")
    return p
