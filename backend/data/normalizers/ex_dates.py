"""Ex-dates scheduled on a day the market did not open (typhoon closures).

When TWSE/TPEx close for a typhoon, ex-rights / ex-dividend trading moves to the next trading day,
but the vendor keeps the originally scheduled date (verified on the full market, 2026-12-02:
209 events on 2013-08-21, 2014-07-23, 2015-07-10, 2016-07-08, 2016-09-28, 2019-08-09,
2019-09-30, 2023-08-03, 2024-07-24/25, 2024-10-02/03, 2024-10-31, ... all weekday closures).

Every consumer (adjustment, price limits, data checks, backtest cash/share events) must see the
event on the day it actually took effect. Back-adjustment is unaffected either way (no bar lies between
the scheduled and the effective day), but price limits, return checks and the backtest's
dividend / share-count events are keyed by the exact date.
"""
from __future__ import annotations

import bisect
from collections.abc import Sequence

import pandas as pd


def effective_ex_dates(actions: pd.DataFrame, trading_days: Sequence[str]) -> pd.DataFrame:
    """Copy of `actions` with ex_date moved to the first trading day on or after it.

    Adds `ex_date_scheduled` (the vendor's date). Events after the last known trading day are
    left unchanged (not yet effective, nothing to map them to).
    """
    if actions.empty or "ex_date" not in actions:
        return actions.assign(ex_date_scheduled=actions.get("ex_date"))
    days = sorted(trading_days)
    out = actions.copy()
    out["ex_date_scheduled"] = out["ex_date"]

    def move(d: str) -> str:
        i = bisect.bisect_left(days, d)
        return days[i] if i < len(days) else d

    out["ex_date"] = out["ex_date"].map(move)
    return out
