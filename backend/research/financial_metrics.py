"""Point-in-time financial metrics (Prompt 04 §4) from FinMind statements.

Only statement rows with available_from <= as_of are used, so a metric "as of" a date never
uses a report that was not yet published (statutory-deadline rule, Stage 6.1/6.2).

Statement conventions (verified on real 2330 data, Stage 6.2):
  income   - single-quarter values           -> TTM = sum of the last 4 quarters
  cashflow - year-to-date cumulative values  -> single quarter = YTD(q) - YTD(q-1) within the fiscal year
  balance  - balances at period end          -> averages use (latest + 4 quarters earlier) / 2
Financial-sector statements (banks, insurers, financial holdings) use different line items;
metrics that need missing items are left empty (never estimated) and lower the completeness score.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from backend.database.db_manager import DatabaseManager

METRICS = ["revenue_ttm", "revenue_yoy", "gross_margin", "operating_margin", "net_margin", "net_income_parent_ttm",
           "roe", "roa", "cfo_ttm", "capex_ttm", "fcf_ttm", "fcf_margin", "fcf_to_net_income", "capex_to_revenue",
           "debt_ratio", "current_ratio", "quick_ratio", "net_cash", "receivables_growth_minus_revenue_growth",
           "inventory_growth_minus_revenue_growth", "cfo_to_net_income"]


def quarterly(db: DatabaseManager, stock_id: str, as_of: str) -> pd.DataFrame:
    """One row per period_end with single-quarter flows and period-end balances (point in time)."""
    return quarterly_from_statements(db.statements_as_of(stock_id, as_of))


def quarterly_from_statements(st: pd.DataFrame) -> pd.DataFrame:
    """Statement rows (period_end, statement, item, value[, available_from]) -> one row per period_end.
    `available` = the date the whole quarter became usable (latest available_from of its rows)."""
    if st.empty:
        return pd.DataFrame()
    wide = st.pivot_table(index="period_end", columns=["statement", "item"], values="value", aggfunc="last")
    wide = wide.sort_index()
    out = pd.DataFrame(index=wide.index)

    def col(statement, item):
        return wide[(statement, item)] if (statement, item) in wide.columns else pd.Series(np.nan, index=wide.index)

    for item in ("Revenue", "GrossProfit", "OperatingIncome", "IncomeAfterTaxes", "EquityAttributableToOwnersOfParent"):
        out[f"q_{item}"] = col("income", item)
    for item in ("CashFlowsFromOperatingActivities", "PropertyAndPlantAndEquipment"):
        ytd = col("cashflow", item)
        # single quarter = YTD(q) - YTD(q-1) where q-1 must be EXACTLY the previous quarter end of the same
        # fiscal year; if it is missing the quarter is NaN (never YTD(Q3) - YTD(Q1) = Q2 + Q3)
        prev = pd.Series([ytd.get(prev_quarter_end(pe), np.nan) for pe in ytd.index], index=ytd.index)
        first_q = ytd.index.str[5:7] == "03"
        out[f"q_{item}"] = np.where(first_q, ytd, ytd - prev)
    for item in ("TotalAssets", "Liabilities", "CurrentAssets", "CurrentLiabilities", "Inventories", "AccountsReceivableNet",
                 "CashAndCashEquivalents", "LongtermBorrowings", "BondsPayable", "ShorttermBorrowings",
                 "LongtermLiabilitiesCurrentPortion", "EquityAttributableToOwnersOfParent"):
        out[f"b_{item}"] = col("balance", item)
    if "available_from" in st:
        out["available"] = st.groupby("period_end")["available_from"].max().reindex(out.index)
    return out


def prev_quarter_end(period_end: str) -> str:
    """'2024-09-30' -> '2024-06-30'; '2024-03-31' -> '2023-12-31'."""
    p = pd.Period(period_end[:7], freq="M") - 3
    return (p.to_timestamp(how="end")).strftime("%Y-%m-%d")


def consecutive(periods: list[str]) -> bool:
    """True if every period end is exactly one quarter after the previous one."""
    return all(prev_quarter_end(b) == a for a, b in zip(periods, periods[1:]))


def _ttm(s: pd.Series) -> float:
    last4 = s.iloc[-4:]
    return float(last4.sum()) if len(last4) == 4 and last4.notna().all() else math.nan


def _div(a: float, b: float) -> float:
    return a / b if b and not math.isnan(a) and not math.isnan(b) and b != 0 else math.nan


def metrics_as_of(db: DatabaseManager, stock_id: str, as_of: str) -> dict:
    return metrics_from_quarterly(quarterly(db, stock_id, as_of), stock_id, as_of)


def metrics_from_quarterly(q: pd.DataFrame, stock_id: str, as_of: str) -> dict:
    """q: quarterly() rows already restricted to what was available at `as_of`."""
    out = {"stock_id": stock_id, "as_of": as_of, "latest_period": None}
    if len(q) < 4:
        return {**out, **{m: math.nan for m in METRICS}, "completeness": 0.0, "note": "fewer than 4 published quarters"}
    # consecutive quarters only: TTM needs the last 4 quarter ends 3 months apart, the year-ago TTM the last 8
    out["latest_period"] = q.index[-1]
    if not consecutive(list(q.index[-4:])):
        return {**out, **{m: math.nan for m in METRICS}, "completeness": 0.0,
                "note": "the last 4 published quarters are not consecutive"}
    cur = q.iloc[-4:]
    prev = q.iloc[-8:-4] if len(q) >= 8 and consecutive(list(q.index[-8:])) else None
    rev, rev_prev = _ttm(cur["q_Revenue"]), _ttm(prev["q_Revenue"]) if prev is not None else math.nan
    ni_parent = _ttm(cur["q_EquityAttributableToOwnersOfParent"])
    ni = _ttm(cur["q_IncomeAfterTaxes"])
    cfo = _ttm(cur["q_CashFlowsFromOperatingActivities"])
    capex = _ttm(cur["q_PropertyAndPlantAndEquipment"])            # acquisitions are negative cash flows
    last = q.iloc[-1]
    ya = f"{int(q.index[-1][:4]) - 1}{q.index[-1][4:]}"
    year_ago = q.loc[ya] if ya in q.index else None
    avg = lambda c: (last[c] + year_ago[c]) / 2 if year_ago is not None else math.nan  # noqa: E731
    debt = sum(x for x in (last.get("b_LongtermBorrowings"), last.get("b_BondsPayable"), last.get("b_ShorttermBorrowings"),
                           last.get("b_LongtermLiabilitiesCurrentPortion")) if x is not None and not math.isnan(x))
    growth = lambda c: _div(last[c], year_ago[c]) - 1 if year_ago is not None else math.nan  # noqa: E731
    rev_yoy = _div(rev, rev_prev) - 1
    m = {
        "revenue_ttm": rev, "revenue_yoy": rev_yoy,
        "gross_margin": _div(_ttm(cur["q_GrossProfit"]), rev), "operating_margin": _div(_ttm(cur["q_OperatingIncome"]), rev),
        "net_margin": _div(ni, rev), "net_income_parent_ttm": ni_parent,
        "roe": _div(ni_parent, avg("b_EquityAttributableToOwnersOfParent")), "roa": _div(ni, avg("b_TotalAssets")),
        "cfo_ttm": cfo, "capex_ttm": -capex if not math.isnan(capex) else math.nan,
        "fcf_ttm": cfo + capex if not (math.isnan(cfo) or math.isnan(capex)) else math.nan,
        "debt_ratio": _div(last["b_Liabilities"], last["b_TotalAssets"]),
        "current_ratio": _div(last["b_CurrentAssets"], last["b_CurrentLiabilities"]),
        "quick_ratio": _div(last["b_CurrentAssets"] - (0 if math.isnan(last["b_Inventories"]) else last["b_Inventories"]),
                            last["b_CurrentLiabilities"]),
        "net_cash": last["b_CashAndCashEquivalents"] - debt if not math.isnan(last["b_CashAndCashEquivalents"]) else math.nan,
        "receivables_growth_minus_revenue_growth": growth("b_AccountsReceivableNet") - rev_yoy,
        "inventory_growth_minus_revenue_growth": growth("b_Inventories") - rev_yoy,
        "cfo_to_net_income": _div(cfo, ni),
    }
    m["fcf_margin"] = _div(m["fcf_ttm"], rev)
    m["fcf_to_net_income"] = _div(m["fcf_ttm"], ni)
    m["capex_to_revenue"] = _div(m["capex_ttm"], rev)
    # year-ago TTM gross margin (needs 8 consecutive quarters); not part of METRICS / completeness
    out["gross_margin_prev_ttm"] = _div(_ttm(prev["q_GrossProfit"]), rev_prev) if prev is not None else math.nan
    vals = [m[k] for k in METRICS]
    out.update(m)
    out["completeness"] = float(np.mean([not (isinstance(v, float) and math.isnan(v)) for v in vals]))
    return out
