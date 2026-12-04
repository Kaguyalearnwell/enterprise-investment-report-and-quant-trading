"""v2-2 satellite engines, exactly as pre-registered in docs/v2_2_preregistration.md (user 2026-12-03).

Every engine is 3 conditions combined with AND, no OR, one parameter set, computed on ADJUSTED prices
of listed bars only (feature_bar). Entry = rising edge of the conditions, THEN the v2 eligibility mask
(backend/v2/signals.py). The signal is known at the close of t; the engine trades at the open of t+1.

S1  pullback in an uptrend
    c1 mid_trend   : adj_close > SMA55 and SMA55 > SMA55 five bars earlier
    c2 pullback    : Wilder RSI(14) <= 45 on at least one of the last 5 bars (t included)
    c3 macd_turn   : MACD(12,26,9) histogram rising from below zero: hist[t] > hist[t-1] and hist[t-1] < 0
S2  lean momentum breakout
    c1 ma_stack    : SMA13 > SMA34 > SMA55 and SMA55 > SMA55 five bars earlier
    c2 bb_breakout : adj_close > upper Bollinger band (20, 2.0, population std)
    c3 volume_prior: adj_volume > 1.5 x SMA(adj_volume, 20) of the 20 bars BEFORE t
S2W comparison variant only (never deployed): S2 + the previous completed week's weekly trend
    (weekly SMA13 > SMA34 > SMA55, SMA55 rising). It has 4 conditions, so it is an ablation, not an engine.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from backend.indicators.core import bollinger, rma, sma
from backend.indicators.weekly import weekly_filter
from backend.v2.signals import EngineSpec, condition_state, entry_events

ENGINES = {
    "S1": EngineSpec("S1", "satellite", ("mid_trend", "pullback", "macd_turn")),
    "S2": EngineSpec("S2", "satellite", ("ma_stack", "bb_breakout", "volume_prior")),
}
ABLATIONS = {"S2W": ("ma_stack", "bb_breakout", "volume_prior", "weekly_trend")}
ADJ_COLS = {"open": "adj_open", "high": "adj_high", "low": "adj_low", "close": "adj_close", "volume": "adj_volume"}
MACD_WARMUP = 26 + 9                      # bars before the EMA-based histogram is used


def wilder_rsi(c: pd.Series, n: int = 14) -> pd.Series:
    d = c.diff()
    gain, loss = d.clip(lower=0), (-d).clip(lower=0)
    ag, al = rma(gain.iloc[1:], n).reindex(c.index), rma(loss.iloc[1:], n).reindex(c.index)
    rs = ag / al
    rsi = 100 - 100 / (1 + rs)
    return rsi.where(al > 0, 100.0).where(ag.notna())


def macd_hist(c: pd.Series) -> pd.Series:
    macd = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    hist = macd - macd.ewm(span=9, adjust=False).mean()
    hist.iloc[:MACD_WARMUP] = np.nan
    return hist


def features(g: pd.DataFrame) -> pd.DataFrame:
    """g: one stock from V2Data.features (raw + adjusted rows, feature_bar flag). Returns a frame indexed by
    date over the feature bars with every condition column (bool) plus close / atr_raw for the signal."""
    f = g[g["feature_bar"]].copy()
    f.index = pd.DatetimeIndex(pd.to_datetime(f["date"]))
    c, v = f["adj_close"].astype(float), f["adj_volume"].astype(float)
    out = pd.DataFrame(index=f.index)
    out["date"], out["close"], out["atr_raw"] = f["date"].to_numpy(), f["close"].to_numpy(), f["atr_raw"].to_numpy()
    m13, m34, m55 = sma(c, 13), sma(c, 34), sma(c, 55)
    rising55 = m55 > m55.shift(5)
    # S1
    out["mid_trend"] = (c > m55) & rising55
    rsi = wilder_rsi(c, 14) if len(c) > 15 else pd.Series(np.nan, index=c.index)
    low_rsi = (rsi <= 45).astype(float).where(rsi.notna())
    out["pullback"] = low_rsi.rolling(5, min_periods=5).max().eq(1.0)
    h = macd_hist(c)
    out["macd_turn"] = (h > h.shift(1)) & (h.shift(1) < 0)
    # S2
    out["ma_stack"] = (m13 > m34) & (m34 > m55) & rising55
    out["bb_breakout"] = c > bollinger(c, 20, 2.0, 0)["bb_upper"]
    out["volume_prior"] = v > 1.5 * sma(v, 20).shift(1)
    # S2W comparison only
    w = weekly_filter(f, {"ma_fast": 13, "ma_mid": 34, "ma_slow": 55}, ADJ_COLS)
    out["weekly_trend"] = w["weekly_trend"] & w["weekly_valid"]
    for col in ("mid_trend", "pullback", "macd_turn", "ma_stack", "bb_breakout", "volume_prior", "weekly_trend"):
        out[col] = out[col].fillna(False).astype(bool)
    return out


def engine_entries(feat: pd.DataFrame, eligible: pd.Series, name: str) -> pd.Series:
    if name in ENGINES:
        st = condition_state(feat, ENGINES[name])
    else:                                                # ablation variant: same edge/mask rule, 4 conditions
        st = pd.Series(True, index=feat.index)
        for col in ABLATIONS[name]:
            st &= feat[col]
    return entry_events(st, eligible)


def build_signals(data, names: list[str], start: str, end: str) -> tuple[dict[str, dict], dict[str, pd.DataFrame]]:
    """-> ({engine: {date: [signal, ...]}}, {sid: features}). Only signals dated in [start, end]."""
    out = {n: {} for n in names}
    feats = {}
    for sid, g in data.features.items():
        if not g["feature_bar"].any():
            continue
        f = features(g)
        feats[sid] = f
        el = data.eligible[sid].set_index("date")["eligible"].reindex(f["date"]).fillna(False).astype(bool)
        el.index = f.index
        for n in names:
            e = engine_entries(f, el, n)
            for ts in f.index[e.to_numpy()]:
                d = f.at[ts, "date"]
                atr = f.at[ts, "atr_raw"]
                if not (start <= d <= end) or atr is None or (isinstance(atr, float) and math.isnan(atr)):
                    continue
                out[n].setdefault(d, []).append({"stock_id": sid, "sleeve": "satellite", "engine": n,
                                                 "signal_date": d, "close": float(f.at[ts, "close"]),
                                                 "atr": float(atr)})
    return out, feats
