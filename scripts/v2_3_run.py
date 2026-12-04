"""v2-3: run the pre-registered core engine (docs/v2_3_preregistration.md). OOS is never loaded.

    python scripts/v2_3_run.py [--random 200] [--stocks ...] [--out v2_3_results]
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.backtesting import performance as pf  # noqa: E402
from backend.config.settings import get_settings  # noqa: E402
from backend.config.strategy_config import load_config  # noqa: E402
from backend.core.logger import setup_logging  # noqa: E402
from backend.database.db_manager import DatabaseManager  # noqa: E402
from backend.experiments.registry import Registry, clean  # noqa: E402
from backend.v2.config import load_v2_config  # noqa: E402
from backend.v2.core import Fundamentals, decision_dates, is_financial, panel, random_table, select  # noqa: E402
from backend.v2.core_engine import CoreRebalancer  # noqa: E402
from backend.v2.data import load  # noqa: E402
from backend.v2.execution import cost_model  # noqa: E402

log = logging.getLogger("v2_3")
PREREG = "docs/v2_3_preregistration.md"
SCENARIOS = ("base", "stress", "low_fee")
KEYS = ("cagr", "total_return", "sharpe", "max_drawdown", "volatility", "exposure_mean")
COST_RATE = 2 * 0.001425 * 0.6 + 0.003 + 2 * 0.0020          # round trip, base costs (factor diagnostic)


def seg_metrics(daily: pd.DataFrame, segments: dict, trades: pd.DataFrame | None = None) -> dict:
    out = {}
    for seg in ("IS", "VALIDATION"):
        a, b = segments[seg]
        d = daily[(daily["date"] >= a) & (daily["date"] <= b)]
        m = pf.equity_metrics(d) if len(d) > 2 else {}
        r = {k: m.get(k) for k in KEYS}
        if trades is not None:
            t = trades[(trades["entry_date"] >= a) & (trades["entry_date"] <= b)] if len(trades) else trades
            r["entries"] = int(len(t))
            closed = t[t["is_closed"] == 1] if len(t) else t
            r["win_rate"] = float((closed["pnl"] > 0).mean()) if len(closed) else None
        out[seg] = r
    return out


def years(daily: pd.DataFrame) -> dict:
    out = {}
    for y, g in daily.assign(y=daily["date"].str[:4]).groupby("y"):
        eq = g["equity"].astype(float)
        out[y] = {"return": float(eq.iloc[-1] / eq.iloc[0] - 1), "max_drawdown": float(1 - (eq / eq.cummax()).min())}
    return out


def curve(days: list[str], rets: dict[str, float], exposure: float = 1.0) -> pd.DataFrame:
    eq, x = [], 1.0
    for d in days:
        x *= 1 + rets.get(d, 0.0)
        eq.append(x)
    return pd.DataFrame({"date": days, "equity": eq, "exposure": exposure})


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--random", type=int, default=200)
    ap.add_argument("--stocks", nargs="*")
    ap.add_argument("--out", default="v2_3_results")
    args = ap.parse_args()
    setup_logging()
    t0 = time.time()
    db = DatabaseManager(get_settings().db_path)
    db.initialize()
    legacy, cfg = load_config(), load_v2_config()
    last = db.read_sql("SELECT MAX(date) d FROM daily_prices_raw").d[0]
    days_all = db.get_trading_days("2015-01-01", last, as_of=last)
    sp = legacy["split"]
    segments = pf.split_segments(days_all, (sp["in_sample"], sp["validation"], sp["out_of_sample"]), sp["embargo_bars"])
    start, end = segments["IS"][0], segments["VALIDATION"][1]            # OOS is never loaded
    log.info("segments %s; loading %s ~ %s (OOS sealed)", segments, start, end)
    data = load(db, cfg, start, end, args.stocks)
    nonfin = [s for s in data.bars if not is_financial(data.meta.get(s, {}).get("industry"))]
    fund = Fundamentals(db, nonfin)
    log.info("loaded %d stocks, %d non-financial with fundamentals (%.0fs)", len(data.bars), len(fund.q), time.time() - t0)

    days = data.days
    elig = {s: data.eligible[s].set_index("date")["eligible"] for s in nonfin}
    tables, dropped, pools = {}, {}, {}
    ddates = decision_dates(days, start, end)
    for d in ddates:
        pool = [s for s in nonfin if bool(elig[s].get(d, False))]
        t, n = panel(fund, d, pool)
        tables[d], dropped[d], pools[d] = t, n, pool
    exec_days = {}
    for d in ddates:
        i = days.index(d)
        if i + 1 < len(days):
            exec_days[days[i + 1]] = d
    log.info("%d decision dates; pool sizes %s (%.0fs)", len(ddates),
             [len(tables[d]) for d in ddates][:6], time.time() - t0)
    mstate = dict(zip(data.tilt.date, data.tilt.state))

    def simulate(selector, scenario="base"):
        r = CoreRebalancer(cfg, cost_model(cfg, scenario)).run(days, data.bars, data.actions, data.meta, exec_days,
                                                                selector, mstate)
        return pd.DataFrame(r.trades), pd.DataFrame(r.daily), r.counters

    reg = Registry(db)
    eid = reg.start("v2_3_core", "v2_engines", {"scenarios": SCENARIOS, "random": args.random}, "IS+VALIDATION",
                    "H-C1: core Sharpe above matched random 5-stock portfolios (IS)", preregistration=PREREG)
    R: dict = {"segments": segments, "universe": len(data.bars), "non_financial_with_fundamentals": len(fund.q),
               "decision_dates": ddates,
               "pool": {d: {"tradable_non_financial": len(pools[d]), "complete_data": len(tables[d]),
                            "dropped_incomplete": dropped[d],
                            "floor_pass": int(tables[d]["floor"].sum()) if len(tables[d]) else 0} for d in ddates},
               "core": {}}
    main_sel = lambda dd, h: select(tables[dd], h)                      # noqa: E731
    for sc in SCENARIOS:
        tr, dl, cn = simulate(main_sel, sc)
        R["core"][sc] = {**seg_metrics(dl, segments, tr), "years": years(dl), "counters": cn}
        reg.trial(eid, f"core/{sc}", {"scenario": sc}, "IS+VALIDATION",
                  {k: R["core"][sc][k] for k in ("IS", "VALIDATION")})
        if sc == "base":
            R["holdings_log"] = tr.sort_values("entry_date")[["stock_id", "decision_date", "entry_date", "exit_date",
                                                               "exit_reason", "return_pct"]].to_dict("records")
        log.info("core %s done (%.0fs)", sc, time.time() - t0)

    R["random"] = {}
    for sc in ("base", "stress"):
        rng = np.random.default_rng(20261203 + (sc == "stress"))
        dist = {"IS": [], "VALIDATION": []}
        for i in range(args.random):
            rt = {d: random_table(t, rng) if len(t) else t for d, t in tables.items()}
            sel = lambda dd, h, rt=rt: select(rt[dd], h, key="random_pct", use_floor=False)   # noqa: E731
            tr, dl, _ = simulate(sel, sc)
            m = seg_metrics(dl, segments, tr)
            for seg in dist:
                dist[seg].append(m[seg].get("sharpe"))
            reg.trial(eid, f"random_{sc}#{i + 1}", {"scenario": sc, "draw": i + 1}, "IS+VALIDATION", m)
        R["random"][sc] = {}
        for seg, vals in dist.items():
            v = np.array([x for x in vals if x is not None and not math.isnan(x)], float)
            s = R["core"][sc][seg].get("sharpe")
            R["random"][sc][seg] = {"core_sharpe": s, "random_median": float(np.median(v)) if len(v) else None,
                                    "random_p05": float(np.percentile(v, 5)) if len(v) else None,
                                    "random_p95": float(np.percentile(v, 95)) if len(v) else None,
                                    "p_value_one_sided": float(((v >= s).sum() + 1) / (len(v) + 1)) if len(v) and s is not None else None}
        log.info("random %s done (%.0fs)", sc, time.time() - t0)

    # ---- benchmarks: daily equal weight (approximation), factor diagnostic, TAIEX, 60% exposure ----------
    adj = {s: data.features[s].set_index("date")[["adj_open", "adj_close"]] for s in nonfin if s in data.features}
    ex_sorted = sorted(exec_days)

    def ew_returns(members_by_exec: dict[str, list[str]], cost: bool = False) -> dict[str, float]:
        rets, prev = {}, set()
        for k, ex in enumerate(ex_sorted):
            mem = members_by_exec.get(ex, [])
            stop = ex_sorted[k + 1] if k + 1 < len(ex_sorted) else None
            span = [d for d in days if d >= ex and (stop is None or d < stop)]
            for j, d in enumerate(span):
                rs = []
                for s in mem:
                    a = adj.get(s)
                    if a is None or d not in a.index:
                        continue
                    if j == 0:
                        o, c = a.at[d, "adj_open"], a.at[d, "adj_close"]
                    else:
                        pd_ = span[j - 1]
                        if pd_ not in a.index:
                            continue
                        o, c = a.at[pd_, "adj_close"], a.at[d, "adj_close"]
                    if o and c and o == o and c == c:
                        rs.append(c / o - 1)
                rets[d] = float(np.mean(rs)) if rs else 0.0
            if cost and mem:
                new = set(mem)
                replaced = len(new - prev) / len(new)
                rets[ex] = rets.get(ex, 0.0) - replaced * COST_RATE
                prev = new
        return rets

    pool_members = {ex: pools[d] for ex, d in exec_days.items()}
    factor_members = {ex: list(tables[d][(tables[d]["floor"]) & (tables[d]["composite_pct"] >= 0.9)].index)
                      if len(tables[d]) else [] for ex, d in exec_days.items()}
    sim_days = [d for d in days if d >= start]
    idx = db.read_sql("SELECT index_id, date, value FROM benchmark_index WHERE index_id='TAIEX' AND date <= ? ORDER BY date",
                      (end,)).set_index("date")["value"]
    taiex = idx.pct_change().to_dict()
    ew = ew_returns(pool_members)
    bench = {
        "TAIEX_total_return": curve(sim_days, taiex),
        "TAIEX_60pct_exposure": curve(sim_days, {d: 0.6 * r for d, r in taiex.items()}, 0.6),
        "equal_weight_pool": curve(sim_days, ew),
        "equal_weight_pool_60pct": curve(sim_days, {d: 0.6 * r for d, r in ew.items()}, 0.6),
        "factor_top10_no_cost": curve(sim_days, ew_returns(factor_members)),
        "factor_top10_base_cost": curve(sim_days, ew_returns(factor_members, cost=True)),
    }
    R["benchmarks"] = {k: seg_metrics(v, segments) for k, v in bench.items()}
    R["factor_size"] = {ex: len(m) for ex, m in factor_members.items()}

    b, s_ = R["core"]["base"], R["core"]["stress"]
    rnd, rnd_s = R["random"]["base"], R["random"]["stress"]
    gt = lambda x, y: x is not None and y is not None and x > y       # noqa: E731
    R["gates"] = {
        "G1_IS_sharpe_gt_random_median": gt(b["IS"]["sharpe"], rnd["IS"]["random_median"]),
        "G2_VAL_sharpe_gt_random_median": gt(b["VALIDATION"]["sharpe"], rnd["VALIDATION"]["random_median"]),
        "G3_IS_random_p_lt_0.05": (rnd["IS"]["p_value_one_sided"] or 1) < 0.05,
        "G4_entries_IS30_VAL8": (b["IS"]["entries"] >= 30) and (b["VALIDATION"]["entries"] >= 8),
        "G5_stress_IS_sharpe_gt_stress_random_median": gt(s_["IS"]["sharpe"], rnd_s["IS"]["random_median"]),
    }
    R["gates"]["candidate_for_OOS"] = all(R["gates"].values())
    R["seconds"] = time.time() - t0
    R["total_trials_in_registry"] = reg.total_trials()
    reg.finish(eid, {"gates": R["gates"]})
    (ROOT / "reports" / f"{args.out}.json").write_text(json.dumps(clean(R), ensure_ascii=False, indent=1, default=str),
                                                       encoding="utf-8")
    write_report(R, ROOT / "reports" / f"{args.out}.md")
    log.info("v2-3 done in %.0f s", R["seconds"])
    return 0


def f(x, d=3):
    return "—" if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))) else (
        f"{x:,}" if isinstance(x, (int, np.integer)) else f"{x:.{d}f}")


def pct(x):
    return "—" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{100 * x:.1f}%"


def write_report(R: dict, path: Path) -> None:
    sg = R["segments"]
    L = ["# v2-3 核心引擎結果（自動產生）", "",
         f"- 預先登記：`{PREREG}`；股票數 {R['universe']}；非金融且有財報 {R['non_financial_with_fundamentals']}",
         f"- In-Sample {sg['IS'][0]} ~ {sg['IS'][1]}；Validation {sg['VALIDATION'][0]} ~ {sg['VALIDATION'][1]}；"
         f"OOS {sg['OOS'][0]} ~ {sg['OOS'][1]} **封存，未載入**",
         f"- 決策日 {len(R['decision_dates'])} 個；實驗登記表試驗總數 {R['total_trials_in_registry']}；執行 {R['seconds'] / 60:.1f} 分鐘",
         "- 等權池與因子診斷為「每日等權」近似；因子診斷扣成本版以換手率估算。", ""]
    cols = [("cagr", "年化", pct), ("total_return", "總報酬", pct), ("sharpe", "Sharpe", f), ("max_drawdown", "MDD", pct),
            ("volatility", "波動", pct), ("exposure_mean", "平均曝險", pct)]
    for seg, nm in (("IS", "In-Sample"), ("VALIDATION", "Validation")):
        L += [f"## {nm}", "", "| 組合 | " + " | ".join(c[1] for c in cols) + " | 新進場 | 勝率 |", "|---|" + "---|" * (len(cols) + 2)]
        for sc, m in R["core"].items():
            mm = m[seg]
            L.append(f"| 核心（{sc}） | " + " | ".join(fn(mm.get(k)) for k, _, fn in cols)
                     + f" | {mm.get('entries')} | {pct(mm.get('win_rate'))} |")
        for k, m in R["benchmarks"].items():
            L.append(f"| {k} | " + " | ".join(fn(m[seg].get(k2)) for k2, _, fn in cols) + " | — | — |")
        rb = R["random"]["base"][seg]
        L.append(f"| 隨機 5 檔（基準成本）中位數 | — | — | {f(rb['random_median'])} | — | — | — | — | — |")
        L.append("")
    L += ["## 隨機 5 檔組合（Sharpe）", "", "| 成本 | 區段 | 核心 | 隨機中位數 | 隨機 5%–95% | 單尾 p |", "|---|---|---|---|---|---|"]
    for sc, segs in R["random"].items():
        for seg, x in segs.items():
            L.append(f"| {sc} | {seg} | {f(x['core_sharpe'])} | {f(x['random_median'])} | "
                     f"{f(x['random_p05'])} ~ {f(x['random_p95'])} | {f(x['p_value_one_sided'])} |")
    ok = lambda b: "✅" if b else "❌"  # noqa: E731
    L += ["", "## 進入 OOS 的門檻（預先登記 §7）", "", "| 門檻 | 結果 |", "|---|---|"]
    L += [f"| {k} | {ok(v)} |" for k, v in R["gates"].items()]
    L += ["", "## 逐年（核心，基準成本）", "", "| 年 | 報酬 | 最大回撤 |", "|---|---|---|"]
    L += [f"| {y} | {pct(m['return'])} | {pct(m['max_drawdown'])} |" for y, m in R["core"]["base"]["years"].items()]
    L += ["", "## 執行計數（核心，基準成本）", "", "- " + "、".join(f"{k} {v}" for k, v in R["core"]["base"]["counters"].items())]
    L += ["", "## 每個決策日的股票池", "", "| 決策日 | 可交易非金融 | 資料完整 | 因資料不完整排除 | 通過底線 | 因子診斷檔數 |", "|---|---|---|---|---|---|"]
    fs = list(R["factor_size"].values())
    for i, (d, p) in enumerate(R["pool"].items()):
        L.append(f"| {d} | {p['tradable_non_financial']} | {p['complete_data']} | {p['dropped_incomplete']} | "
                 f"{p['floor_pass']} | {fs[i] if i < len(fs) else '—'} |")
    L += ["", "## 持股紀錄（核心，基準成本）", "", "| 代號 | 決策日 | 進場 | 出場 | 原因 | 報酬 |", "|---|---|---|---|---|---|"]
    L += [f"| {h['stock_id']} | {h['decision_date']} | {h['entry_date']} | {h['exit_date'] or '—'} | {h['exit_reason']} | "
          f"{pct(h['return_pct'])} |" for h in R["holdings_log"]]
    path.write_text("\n".join(L) + "\n", encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
