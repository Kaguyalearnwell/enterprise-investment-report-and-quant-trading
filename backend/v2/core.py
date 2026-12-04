"""v2-3 core engine: point-in-time two-layer fundamental funnel (docs/v2_3_preregistration.md, locked 2026-12-03).

Decision date D = the first trading day after a statutory filing deadline (03-31, 05-15, 08-14, 11-14) and the
first In-Sample day. Everything on D uses only data available at the close of D:
  statements with available_from <= D (consecutive quarters only), PER/PBR on the last date <= D,
  the v2 tradable pool on D.
Orders execute at the next trading day's open (backend/v2/core_engine.py).
"""
from __future__ import annotations

import bisect
import math
from collections.abc import Sequence

import numpy as np
import pandas as pd

from backend.database.db_manager import DatabaseManager
from backend.research.company_report import FINANCIAL_KEYWORDS
from backend.research.financial_metrics import metrics_from_quarterly, quarterly_from_statements

DEADLINES = ("03-31", "05-15", "08-14", "11-14")
ITEMS = {
    "income": ("Revenue", "GrossProfit", "OperatingIncome", "IncomeAfterTaxes", "EquityAttributableToOwnersOfParent"),
    "cashflow": ("CashFlowsFromOperatingActivities", "PropertyAndPlantAndEquipment"),
    "balance": ("TotalAssets", "Liabilities", "CurrentAssets", "CurrentLiabilities", "Inventories",
                "AccountsReceivableNet", "CashAndCashEquivalents", "LongtermBorrowings", "BondsPayable",
                "ShorttermBorrowings", "LongtermLiabilitiesCurrentPortion", "EquityAttributableToOwnersOfParent"),
}
ENTRY_TOP, HOLD_TOP = 0.90, 0.70          # composite percentile: enter in the top 10%, keep while in the top 30%
WEIGHTS = {"quality": 0.4, "growth": 0.3, "value": 0.3}


def is_financial(industry: str | None) -> bool:
    return any(k in (industry or "") for k in FINANCIAL_KEYWORDS)


def decision_dates(days: Sequence[str], start: str, end: str) -> list[str]:
    """First trading day strictly after each deadline in [start, end], plus `start` itself."""
    days = sorted(days)
    out = {start}
    for y in range(int(start[:4]), int(end[:4]) + 1):
        for md in DEADLINES:
            i = bisect.bisect_right(days, f"{y}-{md}")
            if i < len(days) and start <= days[i] <= end:
                out.add(days[i])
    return sorted(out)


class Fundamentals:
    """Per-stock quarterly table (with the date each quarter became available) and valuation series."""

    def __init__(self, db: DatabaseManager, stock_ids: Sequence[str]):
        self.q: dict[str, pd.DataFrame] = {}
        self.val: dict[str, pd.DataFrame] = {}
        cond = " OR ".join(f"(statement = '{s}' AND item IN ({', '.join(repr(i) for i in items)}))"
                           for s, items in ITEMS.items())
        for sid in stock_ids:
            st = db.read_sql(f"SELECT period_end, statement, item, value, available_from FROM financial_statements "
                             f"WHERE stock_id = ? AND ({cond})", (sid,))
            if len(st):
                self.q[sid] = quarterly_from_statements(st)
            v = db.read_sql("SELECT date, per, pbr FROM valuation_daily WHERE stock_id = ? ORDER BY date", (sid,))
            if len(v):
                self.val[sid] = v

    def row(self, sid: str, d: str) -> dict | None:
        """Every field the funnel needs, as known at the close of d; None if anything is missing."""
        q = self.q.get(sid)
        v = self.val.get(sid)
        if q is None or v is None:
            return None
        qa = q[q["available"] <= d]
        if len(qa) < 8:
            return None
        m = metrics_from_quarterly(qa, sid, d)
        i = bisect.bisect_right(v["date"].tolist(), d) - 1
        if i < 0:
            return None
        per, pbr = v["per"].iloc[i], v["pbr"].iloc[i]
        equity = qa["b_EquityAttributableToOwnersOfParent"].iloc[-1]
        mcap = pbr * equity if pbr and pbr > 0 and equity and equity > 0 else math.nan
        r = {"roe": m.get("roe"), "operating_margin": m.get("operating_margin"), "revenue_yoy": m.get("revenue_yoy"),
             "earnings_yield": 1.0 / per if per and per > 0 else math.nan,
             "fcf_yield": m.get("fcf_ttm") / mcap if mcap == mcap and m.get("fcf_ttm") == m.get("fcf_ttm") else math.nan,
             "cfo_ttm": m.get("cfo_ttm"), "cfo_to_net_income": m.get("cfo_to_net_income"),
             "gross_margin": m.get("gross_margin"), "gross_margin_prev_ttm": m.get("gross_margin_prev_ttm"),
             "latest_period": m.get("latest_period")}
        need = [k for k in r if k != "latest_period"]
        if any(r[k] is None or (isinstance(r[k], float) and math.isnan(r[k])) for k in need):
            return None
        return r


def floor_pass(p: pd.DataFrame) -> pd.Series:
    """Hard floor (all must hold)."""
    return ((p["roe"] > 0.10) & (p["cfo_ttm"] > 0) & (p["cfo_to_net_income"] >= 0.7)
            & ((p["gross_margin"] - p["gross_margin_prev_ttm"]) >= -0.02))


def score(p: pd.DataFrame) -> pd.DataFrame:
    """Percentiles (0-1) over the whole decision-date pool; composite and its percentile."""
    pr = lambda c: p[c].rank(pct=True)                                  # noqa: E731
    out = p.copy()
    out["quality"] = (pr("roe") + pr("operating_margin")) / 2
    out["growth"] = pr("revenue_yoy")
    out["value"] = (pr("earnings_yield") + pr("fcf_yield")) / 2
    out["composite"] = sum(WEIGHTS[k] * out[k] for k in WEIGHTS)
    out["composite_pct"] = out["composite"].rank(pct=True)
    out["floor"] = floor_pass(out)
    return out


def panel(fund: Fundamentals, d: str, pool: Sequence[str]) -> tuple[pd.DataFrame, int]:
    """Scored table for the pool on d -> (table indexed by stock_id, number dropped for incomplete data)."""
    rows, dropped = {}, 0
    for sid in pool:
        r = fund.row(sid, d)
        if r is None:
            dropped += 1
        else:
            rows[sid] = r
    if not rows:
        return pd.DataFrame(), dropped
    return score(pd.DataFrame.from_dict(rows, orient="index")), dropped


def select(table: pd.DataFrame, holdings: Sequence[str], key: str = "composite_pct",
           use_floor: bool = True) -> tuple[set, list]:
    """Buffer rule -> (holdings to keep, candidates to buy in order). Holdings not in the table are dropped."""
    if table.empty:
        return set(), []
    ok = table["floor"] if use_floor else pd.Series(True, index=table.index)
    keep = {s for s in holdings if s in table.index and ok[s] and table.at[s, key] >= HOLD_TOP}
    cand = table[ok & (table[key] >= ENTRY_TOP)].sort_values(key, ascending=False)
    return keep, [s for s in cand.index if s not in keep and s not in set(holdings)]


def random_table(table: pd.DataFrame, rng: np.random.Generator) -> pd.DataFrame:
    """Same pool, random scores (the matched random-portfolio benchmark)."""
    t = table.copy()
    t["random_pct"] = pd.Series(rng.random(len(t)), index=t.index).rank(pct=True)
    return t
