"""v2-3 core engine. MOCK DATA: hand-written tables and bars for one rule each."""
import math

import numpy as np
import pandas as pd
import pytest

from backend.backtesting.engine import Bar
from backend.v2.config import load_v2_config, merge
from backend.v2.core import Fundamentals, decision_dates, floor_pass, random_table, score, select
from backend.v2.core_engine import CoreRebalancer
from backend.v2.execution import cost_model

DAYS = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2021-03-01", periods=60)]   # odd-lot era


@pytest.fixture
def v2cfg():
    return load_v2_config()


def bar(o, c=None, lu=None, ld=None, h=None, l=None):
    c = o if c is None else c
    return Bar(o, max(o, c) if h is None else h, min(o, c) if l is None else l, c, True, 1.0, c, math.nan, 1.0, lu, ld)


def table(rows: dict) -> pd.DataFrame:
    base = {"roe": 0.2, "operating_margin": 0.2, "revenue_yoy": 0.1, "earnings_yield": 0.05, "fcf_yield": 0.05,
            "cfo_ttm": 1.0, "cfo_to_net_income": 1.0, "gross_margin": 0.3, "gross_margin_prev_ttm": 0.3}
    return pd.DataFrame.from_dict({k: {**base, **v} for k, v in rows.items()}, orient="index")


def test_decision_dates_follow_the_statutory_deadlines():
    days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2021-01-04", "2021-12-31")]
    dd = decision_dates(days, "2021-01-04", "2021-12-31")
    assert dd == ["2021-01-04", "2021-04-01", "2021-05-17", "2021-08-16", "2021-11-15"]   # 05-15/08-14/11-14 weekends


def test_floor_each_condition():
    t = table({"ok": {}, "roe": {"roe": 0.10}, "cfo": {"cfo_ttm": -1.0}, "quality": {"cfo_to_net_income": 0.69},
               "gm": {"gross_margin": 0.279}, "gm_ok": {"gross_margin": 0.281}})
    assert floor_pass(t).to_dict() == {"ok": True, "roe": False, "cfo": False, "quality": False, "gm": False,
                                       "gm_ok": True}


def test_score_weights_and_percentiles():
    n = 10
    t = table({f"s{i}": {"roe": 0.11 + i / 100, "operating_margin": 0.1 + i / 100, "revenue_yoy": i / 10,
                         "earnings_yield": 0.01 * (i + 1), "fcf_yield": 0.01 * (i + 1)} for i in range(n)})
    s = score(t)
    assert s.loc["s9", "composite"] == pytest.approx(1.0) and s.loc["s9", "composite_pct"] == pytest.approx(1.0)
    assert s.loc["s0", "quality"] == pytest.approx(0.1)


def test_buffer_rule_keeps_top30_and_enters_only_top10():
    t = pd.DataFrame({"composite_pct": [0.95, 0.92, 0.75, 0.65], "floor": [True, True, True, True]},
                     index=["A", "B", "C", "D"])
    keep, cand = select(t, ["C", "D"])
    assert keep == {"C"} and cand == ["A", "B"]                     # D fell below the top 30%: out
    t.loc["C", "floor"] = False
    assert select(t, ["C"])[0] == set()                              # a broken floor exits even in the top 30%
    keep, cand = select(t, ["X"])
    assert keep == set()                                             # no longer in the pool: out


def test_random_table_ignores_scores_and_floor():
    t = pd.DataFrame({"composite_pct": [0.1, 0.2], "floor": [False, False]}, index=["A", "B"])
    rt = random_table(t, np.random.default_rng(1))
    keep, cand = select(rt, [], key="random_pct", use_floor=False)
    assert len(cand) == 1                                            # top 10% of 2 random scores = 1 stock


def test_point_in_time_row_uses_only_available_quarters():
    f = object.__new__(Fundamentals)
    periods = pd.period_range("2019Q1", "2021Q2", freq="Q").to_timestamp(how="end").strftime("%Y-%m-%d")
    q = pd.DataFrame(index=periods)
    for c in ("q_Revenue", "q_GrossProfit", "q_OperatingIncome", "q_IncomeAfterTaxes", "q_EquityAttributableToOwnersOfParent",
              "q_CashFlowsFromOperatingActivities", "q_PropertyAndPlantAndEquipment"):
        q[c] = {"q_Revenue": 100.0, "q_GrossProfit": 30.0, "q_OperatingIncome": 20.0, "q_IncomeAfterTaxes": 15.0,
                "q_EquityAttributableToOwnersOfParent": 15.0, "q_CashFlowsFromOperatingActivities": 18.0,
                "q_PropertyAndPlantAndEquipment": -5.0}[c]
    for c in ("b_TotalAssets", "b_Liabilities", "b_CurrentAssets", "b_CurrentLiabilities", "b_Inventories",
              "b_AccountsReceivableNet", "b_CashAndCashEquivalents", "b_LongtermBorrowings", "b_BondsPayable",
              "b_ShorttermBorrowings", "b_LongtermLiabilitiesCurrentPortion", "b_EquityAttributableToOwnersOfParent"):
        q[c] = 400.0
    q["available"] = [(pd.Timestamp(p) + pd.Timedelta(days=46)).strftime("%Y-%m-%d") for p in periods]
    f.q = {"X": q}
    f.val = {"X": pd.DataFrame({"date": ["2021-01-04", "2021-08-20"], "per": [10.0, 20.0], "pbr": [2.0, 4.0]})}
    assert f.row("X", "2021-05-10")["latest_period"] == "2020-12-31"  # Q1 2021 available only from 05-16
    r = f.row("X", "2021-05-20")
    assert r["latest_period"] == "2021-03-31"                        # Q2 2021 not available yet
    assert r["earnings_yield"] == pytest.approx(0.1)                 # PER of 2021-01-04, not the later one
    assert f.row("X", "2020-06-01") is None                          # fewer than 8 available quarters


# ---- rebalancer -----------------------------------------------------------------------------------------
def run(cfg, bars, cands, keep=None, exec_days=None, meta=None, days=DAYS):
    exec_days = exec_days or {DAYS[1]: DAYS[0]}
    sel = lambda d, h: (set(h) if keep is None else keep, [c for c in cands if c not in h])   # noqa: E731
    meta = meta or {s: {"industry": s} for s in bars}
    return CoreRebalancer(cfg, cost_model(cfg)).run(days, bars, {}, meta, exec_days, sel, {})


def flat(p=50.0):
    return {d: bar(p) for d in DAYS}


def test_buys_up_to_five_at_twelve_percent(v2cfg):
    bars = {f"{i}": flat() for i in range(1, 8)}
    r = run(v2cfg, bars, list(bars))
    assert r.counters["entries"] == 5
    d = pd.DataFrame(r.daily).iloc[1]
    assert d["market_value"] / d["equity"] == pytest.approx(0.60, abs=0.01)


def test_whole_lot_unaffordable_passes_the_slot_on():
    cfg = load_v2_config()
    old = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2019-03-01", periods=10)]
    bars = {"HI": {d: bar(200.0) for d in old}, "LO": {d: bar(50.0) for d in old}}
    r = run(cfg, bars, ["HI", "LO"], exec_days={old[1]: old[0]}, days=old)
    assert r.counters["whole_lot_unaffordable"] == 1 and r.counters["entries"] == 1   # 1 lot of 200 = 200k > 12%


def test_trim_back_to_twenty_percent(v2cfg):
    b = flat(50.0)
    for d in DAYS[2:]:
        b[d] = bar(150.0)                                            # triples: ~29% of equity
    r = run(v2cfg, {"A": b}, ["A"], exec_days={DAYS[1]: DAYS[0], DAYS[5]: DAYS[4]})
    d = pd.DataFrame(r.daily).set_index("date").loc[DAYS[5]]
    assert r.counters["trims"] == 1 and d["market_value"] / d["equity"] <= 0.2 + 1e-3


def test_limit_up_open_is_not_bought_and_locked_limit_down_defers_the_sale(v2cfg):
    b = flat(50.0)
    b[DAYS[1]] = bar(55.0, lu=55.0)
    r = run(v2cfg, {"A": b}, ["A"])
    assert r.counters.get("limit_up_open") == 1 and r.counters.get("entries", 0) == 0
    b2 = flat(50.0)
    b2[DAYS[5]] = bar(45.0, ld=45.0, h=45.0, l=45.0)                 # one-price limit-down day
    r = run(v2cfg, {"A": b2}, ["A"], keep=set(), exec_days={DAYS[1]: DAYS[0], DAYS[5]: DAYS[4]})
    exits = [t for t in r.trades if t["is_closed"]]
    assert r.counters["sell_deferred"] == 1 and exits[0]["exit_date"] == DAYS[6]


def test_min_notional_and_industry_cap(v2cfg):
    small = merge(v2cfg, {"core": {"target_weight": 0.02}})
    assert run(small, {"A": flat()}, ["A"]).counters.get("below_min_notional") == 1
    meta = {"A": {"industry": "X"}, "B": {"industry": "X"}, "C": {"industry": "X"}}
    r = run(v2cfg, {s: flat() for s in meta}, list(meta), meta=meta)
    assert r.counters["entries"] == 2 and r.counters["industry_cap"] == 1     # 3 x 12% > 25%
