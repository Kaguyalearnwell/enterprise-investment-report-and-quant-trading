"""Load real data for the v2 engine (read-only). Indicators needed by the engine (ATR for stops,
the trend-exit MA) are computed here from adjusted prices, independently of the legacy
strategy's technical_indicators table."""
from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import pandas as pd

from backend.backtesting.engine import Bar
from backend.data.normalizers.ex_dates import effective_ex_dates
from backend.database.db_manager import DatabaseManager
from backend.indicators.core import sma, wilder_atr
from backend.v2.market_tilt import daily_tilt
from backend.v2.universe import eligibility


@dataclass
class V2Data:
    days: list[str]
    bars: dict[str, dict[str, Bar]]
    actions: dict[str, list[dict]]
    meta: dict[str, dict]
    eligible: dict[str, pd.DataFrame]          # sid -> date, median_turnover, eligible
    features: dict[str, pd.DataFrame]          # sid -> raw + adjusted daily frame (for strategy features)
    tilt: pd.DataFrame                         # date, state, satellite_budget
    excluded: dict


def prepare_stock(g: pd.DataFrame, listing_date: str | None, cfg: dict) -> pd.DataFrame:
    """One stock's raw+adjusted daily rows -> adds atr_raw, ma_exit and feature_bar.

    Emerging-board bars (before the listing date) have no price limits and no opening auction:
    they never enter ATR, moving averages or strategy features; warm-up starts at the listing date.
    """
    g = g.sort_values("date").reset_index(drop=True)
    priced = (g["has_price"] == 1) & ((g["date"] >= listing_date) if listing_date else True)
    p = g[priced].copy()
    if len(p):
        atr_adj = wilder_atr(p["adj_high"], p["adj_low"], p["adj_close"], cfg["exits"]["atr_period"])
        p["atr_raw"] = atr_adj * p["close"] / p["adj_close"]
        p["ma_exit"] = sma(p["adj_close"], cfg["bars"]["trend_ma"])
    else:
        p["atr_raw"], p["ma_exit"] = [], []
    g = g.merge(p[["date", "atr_raw", "ma_exit"]], on="date", how="left")
    g["feature_bar"] = priced.to_numpy()
    return g


def universe_ids(db: DatabaseManager, stock_ids: Sequence[str] | None) -> tuple[list[str], dict]:
    ids = list(stock_ids) if stock_ids else db.read_sql(
        "SELECT DISTINCT stock_id FROM daily_prices_adj ORDER BY 1").stock_id.tolist()
    v = db.latest_verdicts(ids).set_index("stock_id")["verdict"].to_dict()
    excluded = {"FAIL": sorted(s for s in ids if v.get(s) == "FAIL"),
                "no_verdict": sorted(s for s in ids if s not in v)}
    drop = {s for lst in excluded.values() for s in lst}
    return [s for s in ids if s not in drop], excluded


def load(db: DatabaseManager, cfg: dict, start: str, end: str, stock_ids: Sequence[str] | None = None,
         warmup_start: str = "2013-01-01") -> V2Data:
    ids, excluded = universe_ids(db, stock_ids)
    days = db.get_trading_days(start, end, as_of=end)
    ph = ",".join("?" * len(ids))
    df = db.read_sql(f"""SELECT r.stock_id, r.date, r.open, r.high, r.low, r.close, r.volume, r.turnover, r.has_price,
                                a.price_factor, a.adj_open, a.adj_high, a.adj_low, a.adj_close, a.adj_volume,
                                l.limit_up, l.limit_down, l.has_limit
                         FROM daily_prices_raw r
                         JOIN daily_prices_adj a ON a.stock_id = r.stock_id AND a.date = r.date
                         LEFT JOIN price_limits l ON l.stock_id = r.stock_id AND l.date = r.date
                         WHERE r.stock_id IN ({ph}) AND r.date BETWEEN ? AND ? ORDER BY r.stock_id, r.date""",
                     (*ids, warmup_start, end))
    m = db.read_sql(f"SELECT stock_id, stock_name, industry_category, delisting_date, listing_date "
                    f"FROM security_master WHERE stock_id IN ({ph})", ids)
    nn = lambda x: None if x is None or (isinstance(x, float) and math.isnan(x)) else x  # noqa: E731
    meta = {r.stock_id: {"name": nn(r.stock_name), "industry": nn(r.industry_category),
                         "delisting_date": nn(r.delisting_date), "listing_date": nn(r.listing_date)}
            for r in m.itertuples(index=False)}
    bars, elig, feats = {}, {}, {}
    for sid, g in df.groupby("stock_id", sort=False):
        g = prepare_stock(g, meta.get(sid, {}).get("listing_date"), cfg)
        feats[sid] = g
        elig[sid] = eligibility(g, cfg, meta.get(sid, {}).get("listing_date"))
        b = {}
        for r in g[g["date"] >= start].itertuples(index=False):
            lim = r.has_limit == 1
            pr = bool(r.has_price)
            b[r.date] = Bar(r.open if pr else math.nan, r.high if pr else math.nan, r.low if pr else math.nan,
                            r.close if pr else math.nan, pr, float(r.price_factor),
                            r.adj_close if pr else math.nan, r.ma_exit if pd.notna(r.ma_exit) else math.nan,
                            r.atr_raw if pd.notna(r.atr_raw) else math.nan,
                            float(r.limit_up) if lim and r.limit_up is not None else None,
                            float(r.limit_down) if lim and r.limit_down is not None else None)
        bars[sid] = b
    acts = db.read_sql(f"""SELECT stock_id, ex_date, action_type, before_price, reference_price
                           FROM corporate_actions WHERE stock_id IN ({ph}) AND ex_date BETWEEN ? AND ?""",
                       (*ids, start, end))
    acts = effective_ex_dates(acts, db.get_trading_days("1990-01-01", "2100-12-31", as_of=end))
    actions: dict[str, list[dict]] = {}
    for r in acts.to_dict("records"):
        actions.setdefault(r["ex_date"], []).append(r)
    t = cfg["market_tilt"]
    idx = db.read_sql("SELECT date, value FROM benchmark_index WHERE index_id = ? AND date <= ? ORDER BY date",
                      (t["index_id"], end))
    tilt = daily_tilt(idx, days, cfg) if len(idx) else pd.DataFrame({"date": days, "state": "neutral",
                                                                    "satellite_budget": cfg["sleeves"]["satellite"]["budget"]})
    return V2Data(days, bars, actions, meta, elig, feats, tilt, excluded)
