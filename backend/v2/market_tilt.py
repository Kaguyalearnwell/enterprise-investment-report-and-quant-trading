"""Market tilt for the satellite budget: ONE locked rule (user decision 2026-12-03), not grid-searched.

Input is the TAIEX TOTAL RETURN index (dividends reinvested), so the June-September ex-dividend
season does not show up as a fake decline. Weekly close = last index value of each ISO week.
  raw state of a completed week: close > SMA20w and > SMA40w -> bull; below both -> bear; else neutral
  (neutral until both averages exist);
  effective state: changes only after the new raw state held for `confirm_weeks` consecutive weeks;
  a trading day uses the effective state of the last COMPLETED week before its own week.
"""
from __future__ import annotations

import pandas as pd


def weekly_states(index: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    t = cfg["market_tilt"]
    d = index.sort_values("date").copy()
    dt = pd.to_datetime(d["date"])
    iso = dt.dt.isocalendar()
    d["week"] = iso["year"].astype(int) * 100 + iso["week"].astype(int)
    w = d.groupby("week").agg(week_end=("date", "last"), close=("value", "last")).reset_index()
    w["ma_s"] = w["close"].rolling(t["ma_short_weeks"], min_periods=t["ma_short_weeks"]).mean()
    w["ma_l"] = w["close"].rolling(t["ma_long_weeks"], min_periods=t["ma_long_weeks"]).mean()
    raw = []
    for r in w.itertuples(index=False):
        if pd.isna(r.ma_s) or pd.isna(r.ma_l):
            raw.append("neutral")
        elif r.close > r.ma_s and r.close > r.ma_l:
            raw.append("bull")
        elif r.close < r.ma_s and r.close < r.ma_l:
            raw.append("bear")
        else:
            raw.append("neutral")
    w["raw_state"] = raw
    eff, cur = [], "neutral"
    n = t["confirm_weeks"]
    for i in range(len(w)):
        last = raw[max(0, i - n + 1): i + 1]
        if len(last) == n and len(set(last)) == 1 and last[0] != cur:
            cur = last[0]
        eff.append(cur)
    w["state"] = eff
    return w


def daily_tilt(index: pd.DataFrame, days: list[str], cfg: dict) -> pd.DataFrame:
    """date -> state and satellite budget, using only completed weeks before each day's week."""
    w = weekly_states(index, cfg)
    budget = cfg["market_tilt"]["satellite_budget"]
    dd = pd.DataFrame({"date": days})
    iso = pd.to_datetime(dd["date"]).dt.isocalendar()
    dd["week"] = iso["year"].astype(int) * 100 + iso["week"].astype(int)
    ws = w[["week", "state", "week_end"]].sort_values("week")
    # previous completed week = the last weekly row with week < this day's week
    m = pd.merge_asof(dd.sort_values("week"), ws.rename(columns={"week": "src_week"}).sort_values("src_week"),
                      left_on="week", right_on="src_week", allow_exact_matches=False, direction="backward")
    m["state"] = m["state"].fillna("neutral")
    m["satellite_budget"] = m["state"].map(budget)
    return m.sort_values("date")[["date", "state", "satellite_budget", "week_end"]].reset_index(drop=True)
