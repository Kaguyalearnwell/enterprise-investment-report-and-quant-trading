"""Point-in-time tradable pool (v2, user decision 2026-12-03).

A stock is eligible at the close of day t when all hold:
  * it traded on t (has_price) and t is on or after its listing date (no emerging-board bars);
  * raw close on t >= min_raw_close (NT$10);
  * median raw daily turnover over its last `turnover_window` traded days (t included) >= NT$50M.
Turnover is the exchange's traded value (Trading_money); when missing it falls back to close x volume.
Everything used is known at the close of t, so the mask can gate a signal formed at that close.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def daily_turnover(raw: pd.DataFrame) -> pd.Series:
    tv = pd.to_numeric(raw.get("turnover"), errors="coerce") if "turnover" in raw else pd.Series(np.nan, index=raw.index)
    fallback = raw["close"].astype(float) * raw["volume"].astype(float)
    return tv.where(tv > 0, fallback)


def eligibility(raw: pd.DataFrame, cfg: dict, listing_date: str | None = None) -> pd.DataFrame:
    """raw: one stock's daily_prices_raw rows. Returns date, median_turnover, eligible."""
    u = cfg["universe"]
    r = raw.sort_values("date").reset_index(drop=True)
    priced = r["has_price"].astype(int) == 1
    if listing_date:
        priced &= r["date"] >= listing_date
    tv = daily_turnover(r).where(priced)
    # rolling over TRADED days only: drop non-priced rows, roll, then align back
    med = tv[priced].rolling(u["turnover_window"], min_periods=u["turnover_window"]).median()
    median = pd.Series(np.nan, index=r.index)
    median[priced] = med
    ok = priced & (r["close"].astype(float) >= u["min_raw_close"]) & (median >= u["min_median_turnover"])
    return pd.DataFrame({"date": r["date"], "median_turnover": median, "eligible": ok.fillna(False)})
