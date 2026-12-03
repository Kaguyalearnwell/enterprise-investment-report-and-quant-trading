"""v2 shared execution layer (v2-1). MOCK DATA: every bar is hand-written for one rule."""
import math

import pandas as pd
import pytest

from backend.backtesting.engine import Bar
from backend.v2.config import load_v2_config, merge
from backend.v2.engine import V2PortfolioEngine
from backend.v2.execution import V2CostModel, cost_model, tick_down, tick_up
from backend.v2.market_tilt import daily_tilt, weekly_states
from backend.v2.signals import EngineSpec, condition_state, entry_events
from backend.v2.universe import eligibility

DAYS = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2021-03-01", periods=80)]   # odd-lot era


@pytest.fixture
def v2cfg():
    return load_v2_config()


def bar(o, h=None, l=None, c=None, atr=1.0, pf=1.0, lu=None, ld=None):
    c = o if c is None else c
    h = max(o, c) if h is None else h
    l = min(o, c) if l is None else l
    return Bar(o, h, l, c, True, pf, c * pf, math.nan, atr, lu, ld)


def flat(price=50.0, atr=1.0, n=len(DAYS)):
    return {d: bar(price, price + 0.2, price - 0.2, price, atr=atr) for d in DAYS[:n]}


def sig(d, sid="1111", sleeve="satellite", close=50.0, atr=1.0, **kw):
    return {"stock_id": sid, "sleeve": sleeve, "engine": "test", "signal_date": d, "close": close, "atr": atr, **kw}


def run(cfg, bars, signals, meta=None, tilt=None, scenario="base"):
    meta = meta or {s: {"industry": s, "name": s} for s in bars}
    return V2PortfolioEngine(cfg, cost_model(cfg, scenario)).run(DAYS, bars, signals, {}, meta, tilt)


# ---- costs ------------------------------------------------------------------------------------------
def test_slippage_is_at_least_one_tick_and_never_crosses_the_limit():
    c = V2CostModel(slippage_bps=20)
    assert c.fill_price(10.0, "buy") == 10.05                  # 20 bps = 0.02 < 1 tick (0.05)
    assert c.fill_price(500.0, "buy") == 501.0                 # 20 bps = 1.0 = 1 tick
    assert c.fill_price(900.0, "buy") == 902.0                 # 20 bps = 1.8 -> rounded up to 2 ticks
    assert c.fill_price(50.0, "sell") == 49.9                  # 20 bps = 0.10 > 1 tick (0.05 below 50)
    assert c.fill_price(20.0, "sell") == 19.95                 # 20 bps = 0.04 -> 1 tick of the band below
    assert c.fill_price(10.0, "buy", limit_up=10.0) == 10.0    # cannot trade above the limit
    assert c.fill_price(10.0, "sell", limit_down=10.0) == 10.0
    assert tick_up(9.99) == 10.0 and tick_down(10.0) == 9.99


# ---- signal interface ---------------------------------------------------------------------------------
def test_engine_spec_allows_at_most_three_conditions():
    EngineSpec("ok", "satellite", ("a", "b", "c"))
    with pytest.raises(ValueError):
        EngineSpec("too_many", "satellite", ("a", "b", "c", "d"))


def test_rising_edge_is_taken_before_the_eligibility_mask():
    f = pd.DataFrame({"a": [False, True, True, True, True, False, True],
                      "b": [True] * 7})
    eligible = pd.Series([True, True, False, True, True, True, False])
    st = condition_state(f, EngineSpec("x", "satellite", ("a", "b")))
    e = entry_events(st, eligible)
    # day 1: edge and eligible -> entry; day 3: eligibility returns while the conditions stayed true -> NO entry
    # day 6: new edge but ineligible -> dropped (not deferred)
    assert e.tolist() == [False, True, False, False, False, False, False]
    legacy = (st & eligible) & ~(st & eligible).shift(1, fill_value=False)
    assert bool(legacy.iloc[3])                                # the legacy definition re-triggered here


# ---- universe -----------------------------------------------------------------------------------------
def test_universe_median_turnover_price_floor_and_listing(v2cfg):
    n = 25
    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2021-01-04", periods=n)]
    raw = pd.DataFrame({"date": dates, "close": [20.0] * n, "volume": [1.0] * n, "has_price": [1] * n,
                        "turnover": [60e6] * 10 + [10e6] * 3 + [60e6] * 12})
    e = eligibility(raw, v2cfg)
    assert not e.eligible.iloc[18]                             # fewer than 20 traded days
    assert e.eligible.iloc[19]                                 # median of 20 days is 60M (a few low days ignored)
    low_price = eligibility(raw.assign(close=9.95), v2cfg)
    assert not low_price.eligible.any()                        # raw close below NT$10
    assert not eligibility(raw, v2cfg, listing_date=dates[-1]).eligible.iloc[:-1].any()


# ---- market tilt ---------------------------------------------------------------------------------------
def test_tilt_needs_two_confirmed_weeks_and_uses_only_completed_weeks(v2cfg):
    cfg = merge(v2cfg, {"market_tilt": {"ma_short_weeks": 2, "ma_long_weeks": 3}})
    days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2024-01-01", periods=45)]
    vals = [100.0] * 20 + [120.0 + i for i in range(25)]       # rally from week 5 (2024-01-29)
    idx = pd.DataFrame({"date": days, "value": vals})
    w = weekly_states(idx, cfg)
    assert w.raw_state.tolist()[4] == "bull" and w.state.tolist()[4] == "neutral"   # first bull week: not yet
    assert w.state.tolist()[5] == "bull"                                            # second consecutive: confirmed
    t = daily_tilt(idx, days, cfg).set_index("date")
    assert t.loc["2024-02-09", "state"] == "neutral"           # week 6 uses week 5 (unconfirmed)
    assert t.loc["2024-02-12", "state"] == "bull"              # week 7 uses week 6 (confirmed)
    assert t.loc["2024-02-12", "satellite_budget"] == 0.45


# ---- engine ---------------------------------------------------------------------------------------------
def test_min_notional_and_min_risk_are_anchored_to_total_equity(v2cfg):
    # wide stop: ATR 6 on a 50 stock -> stop distance 15+; risk budget 10,000 -> ~650 shares (~32,000) OK
    res = run(v2cfg, {"1111": flat(50.0, atr=6.0)}, {DAYS[1]: [sig(DAYS[1], atr=6.0)]})
    assert len(res.trades) == 1
    # a tiny satellite budget leaves room for < NT$25,000 -> skipped although the risk would be >= 2,500
    small = merge(v2cfg, {"sleeves": {"satellite": {"budget": 0.02}}})
    res = run(small, {"1111": flat(50.0, atr=6.0)}, {DAYS[1]: [sig(DAYS[1], atr=6.0)]})
    assert res.trades == [] and any(k.startswith("below_min") for k in res.skipped)
    # the thresholds do NOT shrink with the sleeve: 0.25% of TOTAL equity = 2,500
    assert V2PortfolioEngine(small, cost_model(small)).min_risk_frac * 1_000_000 == pytest.approx(2500)


def test_per_sleeve_stock_caps(v2cfg):
    tight = {"1111": flat(50.0, atr=0.4), "2222": flat(50.0, atr=0.4)}         # small ATR -> weight cap binds
    res = run(v2cfg, tight, {DAYS[1]: [sig(DAYS[1], "1111", "core", atr=0.4), sig(DAYS[1], "2222", "satellite", atr=0.4)]})
    w = {t["stock_id"]: t["invested"] / 1_000_000 for t in res.trades}
    assert w["1111"] == pytest.approx(0.20, abs=0.002) and w["2222"] == pytest.approx(0.15, abs=0.002)


def test_satellite_budget_follows_the_tilt(v2cfg):
    bars = {s: flat(50.0, atr=0.4) for s in ("1111", "2222", "3333", "4444")}
    sigs = {DAYS[1]: [sig(DAYS[1], s, atr=0.4) for s in bars]}
    bear = run(v2cfg, bars, sigs, tilt={d: 0.15 for d in DAYS})
    bull = run(v2cfg, bars, sigs, tilt={d: 0.45 for d in DAYS})
    inv = lambda r: sum(t["invested"] for t in r.trades) / 1_000_000            # noqa: E731
    assert inv(bear) <= 0.15 + 0.002 and inv(bull) > 0.40


def test_one_stock_is_held_by_one_sleeve_only(v2cfg):
    res = run(v2cfg, {"1111": flat()}, {DAYS[1]: [sig(DAYS[1], sleeve="core"), sig(DAYS[1], sleeve="satellite")]})
    assert len(res.trades) == 1 and res.trades[0]["sleeve"] == "core"           # core has priority


def test_trailing_stop_activates_only_after_k_r(v2cfg):
    cfg = merge(v2cfg, {"exits": {"trail_activation_r": 1.5, "trend_exit_ma": 0}})
    b = flat(50.0, atr=1.0)                                     # entry ~50.05, stop ~47.55, 1R ~2.5
    b[DAYS[3]] = bar(51.0, 52.0, 50.5, 52.0)                    # +0.8R: trail not active (legacy would trail 52-3=49)
    b[DAYS[4]] = bar(51.0, 51.0, 49.0, 49.5)                    # would hit a 49 trailing stop, not the 47.55 stop
    res = run(cfg, {"1111": b}, {DAYS[1]: [sig(DAYS[1])]})
    assert res.trades[0]["exit_reason"] == "TIME_STOP"            # never reached 1.5R, never trailed
    legacy = merge(v2cfg, {"exits": {"trail_activation_r": 0.0, "trend_exit_ma": 0}})
    assert run(legacy, {"1111": b}, {DAYS[1]: [sig(DAYS[1])]}).trades[0]["exit_reason"] == "STOP_TRAIL"


def test_ladder_pause_in_the_engine_and_the_hwm_is_never_reset(v2cfg):
    cfg = merge(v2cfg, {"drawdown_ladder": {"cooldown_bars": 5}, "exits": {"trend_exit_ma": 0}})
    # a satellite position loses ~13% of the 400,000 satellite base: 1111 drops from 50 to 10
    b = flat(50.0, atr=0.4)
    for d in DAYS[3:]:
        b[d] = bar(10.0, 10.2, 9.8, 10.0, atr=0.4)
    res = run(cfg, {"1111": b, "2222": flat(50.0, atr=0.4)},
              {DAYS[1]: [sig(DAYS[1], "1111", atr=0.4)], DAYS[5]: [sig(DAYS[5], "2222", atr=0.4)]})
    daily = pd.DataFrame(res.daily).set_index("date")
    assert daily.loc[DAYS[3], "satellite_drawdown"] >= 0.12 and daily.loc[DAYS[3], "satellite_ladder"] == "paused"
    assert res.skipped.get("sleeve_paused:satellite") == 1                      # DAYS[6] entry refused
    assert daily.loc[DAYS[9], "satellite_ladder"] == "restart"                  # cooldown over, market not bear
    assert daily.loc[DAYS[9], "satellite_drawdown"] >= 0.12                     # high-water mark NOT reset


# ---- v2-1 fixes (2026-12-03) ------------------------------------------------------------------------
def test_reduced_target_risk_never_freezes_entries(v2cfg):
    # target risk exactly at the 0.25% floor: whole-share rounding lands just below it
    cfg = merge(v2cfg, {"sleeves": {"satellite": {"risk_per_trade": 0.0025, "max_weight_per_stock": 0.5}}})
    b = {"1111": flat(50.0, atr=0.95)}                  # per-share risk ~2.37 -> floor(2500/2.37) shares
    res = run(cfg, b, {DAYS[1]: [sig(DAYS[1], atr=0.95)]})
    assert len(res.trades) == 1
    t = res.trades[0]
    assert t["shares"] * (t["entry_price"] - t["initial_stop"]) < 2500     # below the absolute floor ...
    old_rule = merge(cfg, {"account": {"min_risk_vs_target": 10.0}})        # ... which alone used to reject it
    assert run(old_rule, b, {DAYS[1]: [sig(DAYS[1], atr=0.95)]}).trades == []


def test_min_notional_still_applies_with_the_relaxed_risk_floor(v2cfg):
    cfg = merge(v2cfg, {"sleeves": {"satellite": {"risk_per_trade": 0.0025}}})
    res = run(cfg, {"1111": flat(50.0, atr=20.0)}, {DAYS[1]: [sig(DAYS[1], atr=20.0)]})   # ~50 shares = NT$2,500
    assert res.trades == [] and any(k.startswith("below_min_notional") for k in res.skipped)


def test_exit_rules_are_per_engine(v2cfg):
    def ma_bar(o, c, ma):
        return Bar(o, max(o, c) + 0.1, min(o, c) - 0.1, c, True, 1.0, c, ma, 1.0, None, None)
    b = {d: ma_bar(50.0, 50.0, 45.0) for d in DAYS}
    for d in DAYS[4:6]:
        b[d] = ma_bar(49.0, 48.9, 49.5)                    # two closes below the MA34, stops not touched
    s = {DAYS[1]: [{**sig(DAYS[1], "1111"), "engine": "S1"}, {**sig(DAYS[1], "2222"), "engine": "S2"}]}
    res = run(v2cfg, {"1111": b, "2222": dict(b)}, s)
    reason = {t["stock_id"]: t["exit_reason"] for t in res.trades}
    assert reason["2222"] == "TREND_MA34" and reason["1111"] != "TREND_MA34"    # S1 has the MA exit off
    with pytest.raises(ValueError):
        V2PortfolioEngine(merge(v2cfg, {"engines": {"S1": {"exits": {"trend_exit_ma": 20}}}}), cost_model(v2cfg))


def test_off_grid_prices_are_aligned_adversely_before_the_tick():
    assert tick_up(50.03) == 50.2                          # 50.03 -> 50.1 -> +1 tick
    assert tick_down(47.537) == 47.45                      # 47.537 -> 47.50 -> -1 tick
    px = V2CostModel(slippage_bps=20).fill_price(47.537, "sell")
    assert px == 47.4 and round(px / 0.05) * 0.05 == pytest.approx(px)      # on the 0.05 grid


def test_emerging_board_bars_do_not_warm_up_indicators(v2cfg):
    from backend.v2.data import prepare_stock
    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2021-01-04", periods=40)]
    g = pd.DataFrame({"date": dates, "has_price": 1, "open": 50.0, "high": 51.0, "low": 49.0, "close": 50.0,
                      "adj_high": 51.0, "adj_low": 49.0, "adj_close": 50.0})
    out = prepare_stock(g, dates[20], v2cfg)
    assert not out.feature_bar.iloc[:20].any() and out.atr_raw.iloc[:20].isna().all()
    assert out.atr_raw.iloc[20:33].isna().all() and pd.notna(out.atr_raw.iloc[33])   # 14 bars from the listing


# ---- option B ladder (2026-12-03) --------------------------------------------------------------------
def ladder(**kw):
    from backend.v2.ladder import Ladder
    return Ladder(**{"pause_at": 0.15, "halve_at": 0.10, "recover_below": 0.08, "cooldown": 3,
                     "repause_drop": 0.05, "hwm": 100.0, **kw})


def test_ladder_halves_with_hysteresis():
    L = ladder()
    assert L.update(95) == 1.0 and L.update(90) == 0.5            # -10%: half
    assert L.update(91.5) == 0.5                                   # -8.5%: still half (hysteresis)
    assert L.update(92.5) == 1.0                                   # -7.5% < 8%: normal


def test_ladder_restart_needs_cooldown_and_a_non_bear_market_and_keeps_the_hwm():
    L = ladder()
    assert L.update(84) == 0.0                                     # -16%: paused
    assert [L.update(84, "neutral") for _ in range(2)] == [0.0, 0.0]
    assert L.update(84, "bear") == 0.0                             # cooldown over but bear: still paused
    assert L.update(84, "bear") == 0.0
    assert L.update(84, "neutral") == 0.5 and L.state == "restart"
    assert L.hwm == 100.0 and L.drawdown(84) == pytest.approx(0.16)
    assert L.update(90) == 0.5                                     # recovering but no new high: still 0.5
    assert L.update(100.5) == 1.0                                  # new all-time high: normal


def test_ladder_repauses_after_a_further_5pct_drop_from_the_restart():
    L = ladder()
    L.update(84)
    for _ in range(3):
        L.update(84, "neutral")
    assert L.state == "restart" and L.restart_nav == 84
    assert L.update(80.5) == 0.5                                   # -4.2% from the restart NAV
    assert L.update(79.8) == 0.0 and L.state == "paused"           # -5% from the restart NAV: paused again


def test_account_brake_blocks_every_sleeve(v2cfg):
    cfg = merge(v2cfg, {"drawdown_ladder": {"account_brake": 0.05, "cooldown_bars": 50}, "exits": {"trend_exit_ma": 0},
                        "sleeves": {"satellite": {"max_weight_per_stock": 0.5, "budget": 0.6}}})
    b = flat(50.0, atr=0.4)
    for d in DAYS[3:]:
        b[d] = bar(10.0, 10.2, 9.8, 10.0, atr=0.4)
    res = run(cfg, {"1111": b, "2222": flat(50.0, atr=0.4)},
              {DAYS[1]: [sig(DAYS[1], "1111", atr=0.4)], DAYS[5]: [sig(DAYS[5], "2222", "core", atr=0.4)]})
    assert res.skipped.get("account_brake") == 1                   # the CORE entry is refused as well
