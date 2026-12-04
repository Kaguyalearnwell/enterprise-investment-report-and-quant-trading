"""v2-2 satellite engine features. MOCK DATA (synthetic price paths), checked against reference loops."""
import numpy as np
import pandas as pd
import pytest

from backend.v2.strategies import ABLATIONS, ENGINES, MACD_WARMUP, engine_entries, features, macd_hist, wilder_rsi


def frame(close, volume=None, listed_from=0):
    n = len(close)
    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2019-01-01", periods=n)]
    c = np.asarray(close, float)
    v = np.full(n, 1e6) if volume is None else np.asarray(volume, float)
    return pd.DataFrame({"date": dates, "close": c, "adj_open": c, "adj_high": c * 1.01, "adj_low": c * 0.99,
                         "adj_close": c, "adj_volume": v, "atr_raw": c * 0.02,
                         "feature_bar": np.arange(n) >= listed_from})


def test_rsi_matches_a_reference_wilder_loop():
    rng = np.random.default_rng(1)
    c = pd.Series(100 + rng.normal(0, 1, 80).cumsum())
    d = c.diff().to_numpy()
    g, l = np.clip(d, 0, None), np.clip(-d, 0, None)
    ag, al = g[1:15].mean(), l[1:15].mean()
    ref = {14: 100 - 100 / (1 + ag / al)}
    for i in range(15, 80):
        ag, al = (ag * 13 + g[i]) / 14, (al * 13 + l[i]) / 14
        ref[i] = 100 - 100 / (1 + ag / al)
    rsi = wilder_rsi(c, 14)
    assert rsi.iloc[:14].isna().all()
    for i, v in ref.items():
        assert rsi.iloc[i] == pytest.approx(v, rel=1e-9)


def test_macd_histogram_has_a_warmup():
    h = macd_hist(pd.Series(np.linspace(10, 20, 60)))
    assert h.iloc[:MACD_WARMUP].isna().all() and h.iloc[MACD_WARMUP:].notna().all()


def test_engines_have_three_conditions_and_s2w_is_only_an_ablation():
    assert all(len(e.conditions) == 3 for e in ENGINES.values())
    assert "S2W" not in ENGINES and len(ABLATIONS["S2W"]) == 4


def test_volume_confirmation_uses_the_prior_20_days_only():
    vol = [100.0] * 30 + [160.0]                           # 1.6x the prior 20-day average
    f = features(frame(np.full(31, 50.0), vol))
    assert bool(f["volume_prior"].iloc[-1])                # prior SMA = 100 -> 160 > 150
    vol2 = [100.0] * 30 + [149.0]
    assert not bool(features(frame(np.full(31, 50.0), vol2))["volume_prior"].iloc[-1])


def test_s1_pullback_and_macd_turn_on_a_synthetic_path():
    up = np.linspace(50, 80, 90)                           # uptrend: MA55 rising, price above it
    dip = np.linspace(80, 74, 8)                           # pullback: RSI falls, MACD histogram negative
    turn = np.array([74.5, 75.5])                          # first up days: histogram rises from below zero
    f = features(frame(np.r_[up, dip, turn]))
    last = f.iloc[-1]
    assert last["mid_trend"] and last["pullback"] and last["macd_turn"]
    assert not f["macd_turn"].iloc[:MACD_WARMUP].any()


def test_entries_take_the_edge_before_the_mask_and_ignore_unlisted_bars():
    up = np.linspace(50, 80, 90)
    dip = np.linspace(80, 74, 8)
    turn = np.array([74.5, 75.5])
    g = frame(np.r_[up, dip, turn], listed_from=30)
    f = features(g)
    assert len(f) == len(g) - 30                           # emerging-board bars never become feature rows
    eligible = pd.Series(True, index=f.index)
    e = engine_entries(f, eligible, "S1")
    assert e.sum() >= 1
    eligible.loc[e[e].index] = False                       # the edge falls on an ineligible day ...
    assert not engine_entries(f, eligible, "S1").loc[e[e].index].any()    # ... and is dropped, not deferred
