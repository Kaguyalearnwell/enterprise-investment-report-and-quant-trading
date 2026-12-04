"""Cycle-peak risk hint for the company research sheet (docs/v2_closure_report.md §4). INFORMATION ONLY.

Why it exists: the v2-3 In-Sample signal diagnostic (reports/v2_3_signal_diagnostic.*) found that the fundamental
funnel failed because it systematically bought companies whose every number looked extreme at the top of their
cycle (2018 passive components / silicon wafers, 2021 container shipping, gloves, display-driver ICs):
  * ROE peak gap (TTM ROE minus the mean of the two previous years) had rank IC -0.041 (t -2.13);
  * stocks in BOTH the cheapest P/E tercile and the fastest revenue-growth tercile trailed the pool by
    1.50% per rebalance period, while cheap stocks with low growth were +0.95%.
The evidence is In-Sample only, from 19 signals examined, and the deciles were not monotonic: weak evidence.
So this module only DESCRIBES where a company sits; it is not a rating, a score or a trade signal, and it is
not used by any backtest.

Definitions (identical to the diagnostic, backend/v2/signal_diag.py::long_horizon):
  annual ROE year k = parent net income over the 4 quarters ending 4k quarters before the latest one
                      / parent equity at the end of that window (12 consecutive quarters required);
  ROE peak gap      = ROE year 0 - mean(ROE year 1, ROE year 2);
  revenue YoY       = TTM revenue / previous TTM revenue - 1 (8 consecutive quarters required);
  P/E               = the latest PER on or before `as_of` (PER <= 0 means losses: never "low P/E").
Percentiles are cross-sectional on `as_of` over every non-financial common stock with the input available
(the diagnostic used the tradable v2 pool instead; disclosed in the output). The ROE here uses END-of-window
equity, like the diagnostic; the report's sections 1-2 use the average of the start and end equity, so this ROE is
lower when equity grows fast (stated in the output).

Monthly revenue momentum (`revenue_momentum`) is a plain description added after looking at the 2018 Yageo case:
it has NO backtest or statistical evidence, and Jan/Feb (Lunar New Year) distort 3-month comparisons.
"""
from __future__ import annotations

import math
from collections import OrderedDict

import numpy as np
import pandas as pd

from backend.database.db_manager import DatabaseManager
from backend.research.financial_metrics import consecutive
from backend.v2.signal_diag import long_horizon

FINANCIAL_KEYWORDS = ("金融", "保險", "銀行", "證券")
LOW_PE_PCT, HIGH_GROWTH_PCT, TOP_GAP_PCT = 1 / 3, 2 / 3, 0.90
PER_STALE_DAYS = 14                     # a PER older than this (vs the latest quote date) is not used
_CACHE: OrderedDict = OrderedDict()
_CACHE_SIZE = 8

CONTEXT = [
    ("依據：v2-3 訊號診斷（In-Sample 2015–2022，28 個再平衡期）。ROE 高峰差的 Rank IC −0.041（t −2.13）；"
    "同時落在「本益比最低三分之一」與「營收年增最高三分之一」的股票，每期平均落後股票池 1.50%。"),
    ("限制：只有 In-Sample、共檢查 19 個指標（多重比較）、10 分位不單調，屬弱證據。"
    "這是研究時的提醒（例如 2018 年被動元件、2021 年貨櫃航運與驅動 IC），不是評級、分數或買賣訊號。"),
]


MOMENTUM_NOTE = ("僅為現況事實描述（由 2018 年國巨個案啟發），沒有統計或回測證據；"
                 "1–2 月受農曆年影響，含這兩個月的 3 個月比較要特別留意季節性。")


def _finite(x) -> bool:
    return x is not None and isinstance(x, (int, float, np.floating)) and math.isfinite(x)


def _revenue_yoy(q: pd.DataFrame) -> float:
    if len(q) < 8 or not consecutive(list(q.index[-8:])):
        return math.nan
    r = q["q_Revenue"].iloc[-8:]
    if r.isna().any():
        return math.nan
    prev, cur = r.iloc[:4].sum(), r.iloc[4:].sum()
    return float(cur / prev - 1) if prev > 0 else math.nan


def _annual_roes(q: pd.DataFrame) -> list[float]:
    ni, eq = q["q_EquityAttributableToOwnersOfParent"], q["b_EquityAttributableToOwnersOfParent"]
    out = []
    for k in range(3):
        end = len(q) - 4 * k
        w, e = ni.iloc[end - 4:end], eq.iloc[end - 1]
        out.append(float(w.sum() / e) if len(w) == 4 and w.notna().all() and _finite(e) and e > 0 else math.nan)
    return out


def _month_index(ym: str) -> int:
    return int(ym[:4]) * 12 + int(ym[5:7]) - 1


def revenue_momentum(db: DatabaseManager, stock_id: str, as_of: str) -> dict:
    """Facts about the latest monthly revenues known on `as_of` (available_from <= as_of); no judgement."""
    rev = db.revenue_as_of(stock_id, as_of)
    rev = rev[rev["revenue"].notna()][["revenue_month", "revenue", "available_from"]]
    out = {"available": False, "note": MOMENTUM_NOTE}
    if rev.empty:
        return {**out, "reason": "沒有已公布的月營收"}
    rev = rev.sort_values("revenue_month")
    latest = rev.iloc[-1]
    li = _month_index(latest["revenue_month"])
    by_idx = {_month_index(m): float(v) for m, v in zip(rev["revenue_month"], rev["revenue"])}
    out.update({"available": True, "latest_month": latest["revenue_month"], "latest_revenue": float(latest["revenue"]),
                "latest_available_from": latest["available_from"]})
    six = [by_idx.get(li - k) for k in range(6)]                    # latest first
    if all(v is not None for v in six) and sum(six[3:]) > 0:
        last3, prev3 = sum(six[:3]), sum(six[3:])
        out.update({"last3": last3, "prev3": prev3, "momentum_3m": last3 / prev3,
                    "last3_months": [_ym(li - 2), _ym(li)], "prev3_months": [_ym(li - 5), _ym(li - 3)]})
    else:
        out["momentum_3m"] = None
        out["momentum_reason"] = "最近 6 個月的月營收不連續或缺值"
    window = {i: by_idx[i] for i in range(li - 11, li + 1) if i in by_idx}
    pi = max(window, key=lambda i: (window[i], i))                  # ties: the most recent peak
    out.update({"months_in_window": len(window), "peak_month": _ym(pi), "peak_revenue": window[pi],
                "drawdown_from_peak": (float(latest["revenue"]) / window[pi] - 1) if window[pi] > 0 else None,
                "months_since_peak": li - pi})
    return out


def _ym(i: int) -> str:
    return f"{i // 12:04d}-{i % 12 + 1:02d}"


def cross_section(db: DatabaseManager, as_of: str) -> pd.DataFrame:
    """Per non-financial common stock on `as_of`: per, revenue_yoy, roe_y0..2, roe_peak_gap and their percentiles."""
    key = (str(db.path), as_of)
    if key in _CACHE:
        _CACHE.move_to_end(key)
        return _CACHE[key]
    m = db.read_sql("SELECT stock_id, industry_category, delisting_date FROM security_master WHERE security_type='common'")
    m = m[~m["industry_category"].fillna("").map(lambda s: any(k in s for k in FINANCIAL_KEYWORDS))]
    m = m[m["delisting_date"].isna() | (m["delisting_date"] > as_of)]
    ids = set(m["stock_id"])
    start = f"{int(as_of[:4]) - 5}-01-01"                    # 12+ quarters of history is enough
    st = db.read_sql("""SELECT stock_id, period_end, statement, item, value FROM financial_statements
                        WHERE available_from <= ? AND period_end >= ? AND (
                          (statement='income' AND item IN ('Revenue','OperatingIncome','EquityAttributableToOwnersOfParent'))
                          OR (statement='balance' AND item='EquityAttributableToOwnersOfParent'))""", (as_of, start))
    st = st[st["stock_id"].isin(ids)]
    rows = {}
    if len(st):
        w = st.pivot_table(index=["stock_id", "period_end"], columns=["statement", "item"], values="value", aggfunc="last")
        names = {("income", "Revenue"): "q_Revenue", ("income", "OperatingIncome"): "q_OperatingIncome",
                 ("income", "EquityAttributableToOwnersOfParent"): "q_EquityAttributableToOwnersOfParent",
                 ("balance", "EquityAttributableToOwnersOfParent"): "b_EquityAttributableToOwnersOfParent"}
        w = w.reindex(columns=list(names)).set_axis(list(names.values()), axis=1)
        for sid, g in w.groupby(level=0, sort=False):
            q = g.droplevel(0).sort_index()
            lh = long_horizon(q)
            y = _annual_roes(q) if _finite(lh["roe_peak_gap"]) else [math.nan] * 3
            rows[sid] = {"revenue_yoy": _revenue_yoy(q), "roe_peak_gap": lh["roe_peak_gap"],
                         "roe_y0": y[0], "roe_y1": y[1], "roe_y2": y[2], "latest_period": q.index[-1]}
    cs = pd.DataFrame.from_dict(rows, orient="index") if rows else pd.DataFrame(
        columns=["revenue_yoy", "roe_peak_gap", "roe_y0", "roe_y1", "roe_y2", "latest_period"])
    v = db.read_sql("SELECT stock_id, date, per FROM valuation_daily WHERE date <= ? AND date >= ? ORDER BY date",
                    (as_of, (pd.Timestamp(as_of) - pd.Timedelta(days=60)).strftime("%Y-%m-%d")))
    if len(v):
        last_quote = v["date"].max()
        fresh = (pd.Timestamp(last_quote) - pd.Timedelta(days=PER_STALE_DAYS)).strftime("%Y-%m-%d")
        v = v[v["stock_id"].isin(ids) & (v["date"] >= fresh)].groupby("stock_id").last()
        cs = cs.join(v[["per", "date"]].rename(columns={"date": "per_date"}), how="outer")
    else:
        cs["per"], cs["per_date"] = math.nan, None
    pos = cs["per"].where(cs["per"] > 0)
    cs["per_pct"] = pos.rank(pct=True)                       # low P/E -> low percentile
    cs["revenue_yoy_pct"] = cs["revenue_yoy"].rank(pct=True)
    cs["roe_peak_gap_pct"] = cs["roe_peak_gap"].rank(pct=True)
    _CACHE[key] = cs
    if len(_CACHE) > _CACHE_SIZE:
        _CACHE.popitem(last=False)
    return cs


def hint(db: DatabaseManager, stock_id: str, as_of: str, financial: bool = False) -> dict:
    """Where `stock_id` sits on `as_of`; flags only describe the position, they never recommend anything."""
    base = {"as_of": as_of, "context": CONTEXT,
            "definition": "ROE = 近四季母公司淨利 ÷ 期末母公司權益；ROE 高峰差 = 近四季 ROE − 前兩年 ROE 平均；"
                          "百分位為當日全市場非金融普通股（有該數值者）的截面排名。"
                          "注意：第 1、2 節的 ROE 分母是期初（一年前）與期末權益的平均；本節沿用訊號診斷的定義，"
                          "分母是期末權益，獲利快速成長、權益跟著變大時，本節的 ROE 會比第 1、2 節低。",
            "revenue_momentum": revenue_momentum(db, stock_id, as_of)}
    if financial:
        return {**base, "available": False, "reason": "金融業的獲利循環與一般產業不同，不提供此提示"}
    cs = cross_section(db, as_of)
    if stock_id not in cs.index:
        return {**base, "available": False, "reason": "沒有可用的財報或本益比資料"}
    r = cs.loc[stock_id]
    num = lambda x: float(x) if _finite(x) else None        
    per, per_pct, yoy_pct, gap_pct = num(r.get("per")), num(r.get("per_pct")), num(r.get("revenue_yoy_pct")), \
        num(r.get("roe_peak_gap_pct"))
    zone = None if yoy_pct is None or per is None else bool(per > 0 and per_pct is not None
                                                             and per_pct <= LOW_PE_PCT and yoy_pct >= HIGH_GROWTH_PCT)
    top_gap = None if gap_pct is None else bool(gap_pct >= TOP_GAP_PCT)
    flags = []
    if zone:
        flags.append("同時落在「本益比最低三分之一」與「營收年增最高三分之一」：歷史上常見於景氣循環高點（獲利暴增、市場預期將回落）")
    if top_gap:
        flags.append("ROE 高峰差位於全市場前 10%：近四季 ROE 明顯高於自己前兩年的水準")
    if num(r.get("roe_y0")) is not None and num(r.get("roe_y0")) > 0.5:
        flags.append("近四季 ROE 超過 50%：請確認是否為一次性或循環性的獲利高峰")
    return {**base, "available": True, "universe": int((cs["per"] > 0).sum()),     # same population as per_pct
            "latest_period": r.get("latest_period"), "per": per, "per_date": r.get("per_date"),
            "per_percentile": per_pct, "revenue_yoy": num(r.get("revenue_yoy")), "revenue_yoy_percentile": yoy_pct,
            "roe_years": [num(r.get("roe_y0")), num(r.get("roe_y1")), num(r.get("roe_y2"))],
            "roe_peak_gap": num(r.get("roe_peak_gap")), "roe_peak_gap_percentile": gap_pct,
            "low_pe_high_growth_zone": zone, "peak_gap_top_decile": top_gap, "flags": flags}
