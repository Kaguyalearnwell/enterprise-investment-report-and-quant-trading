"""v2-2: run the pre-registered satellite engines (docs/v2_2_preregistration.md). OOS is never loaded.

    python scripts/v2_2_run.py [--random 200] [--stocks ...] [--out v2_2_results]

Writes reports/<out>.md and .json and registers every trial in the experiment registry.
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
from backend.experiments.stats import holm  # noqa: E402
from backend.v2.config import load_v2_config  # noqa: E402
from backend.v2.data import load  # noqa: E402
from backend.v2.engine import V2PortfolioEngine  # noqa: E402
from backend.v2.execution import cost_model  # noqa: E402
from backend.v2.strategies import build_signals  # noqa: E402

log = logging.getLogger("v2_2")
PREREG = "docs/v2_2_preregistration.md"
VARIANTS = {"S1": ["S1"], "S2": ["S2"], "S1+S2": ["S1", "S2"], "S2W": ["S2W"]}
PRIMARY = ("S1", "S2")
SCENARIOS = ("base", "stress", "low_fee")
KEYS = ("trades", "win_rate", "profit_factor", "expectancy_r", "aggregate_r", "median_r", "cagr", "sharpe",
        "max_drawdown", "exposure_mean", "total_costs")
GATE_MIN_TRADES = {"IS": 100, "VALIDATION": 30}


def merge_signals(parts: list[dict]) -> dict:
    out: dict[str, list] = {}
    for p in parts:
        for d, lst in p.items():
            out.setdefault(d, []).extend(lst)
    return out


def segment_metrics(trades: pd.DataFrame, daily: pd.DataFrame, segments: dict, rf: float = 0.0) -> dict:
    out = {}
    for seg in ("IS", "VALIDATION"):
        a, b = segments[seg]
        d = daily[(daily["date"] >= a) & (daily["date"] <= b)]
        t = trades[(trades["is_closed"] == 1) & (trades["entry_date"] >= a) & (trades["entry_date"] <= b)] \
            if len(trades) else trades
        m = {**pf.equity_metrics(d, rf), **(pf.trade_metrics(t, d) if len(t) else {"trades": 0})}
        out[seg] = {k: m.get(k) for k in KEYS}
    years = {}
    for y, g in daily.assign(y=daily["date"].str[:4]).groupby("y"):
        eq = g["equity"].astype(float)
        years[y] = {"return": float(eq.iloc[-1] / eq.iloc[0] - 1), "max_drawdown": float(1 - (eq / eq.cummax()).min())}
    out["years"] = years
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--random", type=int, default=200)
    ap.add_argument("--stocks", nargs="*")
    ap.add_argument("--out", default="v2_2_results")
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
    log.info("loaded %d stocks (%.0fs)", len(data.bars), time.time() - t0)
    sigs, feats = build_signals(data, ["S1", "S2", "S2W"], start, end)
    log.info("signals: %s (%.0fs)", {k: sum(len(v) for v in s.values()) for k, s in sigs.items()}, time.time() - t0)
    tilt = dict(zip(data.tilt.date, data.tilt.satellite_budget))
    mstate = dict(zip(data.tilt.date, data.tilt.state))

    def simulate(signals, scenario="base"):
        r = V2PortfolioEngine(cfg, cost_model(cfg, scenario)).run(data.days, data.bars, signals, data.actions,
                                                                   data.meta, tilt, mstate)
        return pd.DataFrame(r.trades), pd.DataFrame(r.daily), r.skipped

    reg = Registry(db)
    eid = reg.start("v2_2_satellite", "v2_engines", {"variants": VARIANTS, "scenarios": SCENARIOS,
                                                     "random": args.random}, "IS+VALIDATION",
                    "H-S1, H-S2: aggregate R above matched random entry (IS)", preregistration=PREREG)
    R: dict = {"segments": segments, "universe": len(data.bars), "excluded": data.excluded,
               "tilt_days": data.tilt.state.value_counts().to_dict(), "variants": {}, "skipped": {}}
    for name, parts in VARIANTS.items():
        for sc in SCENARIOS:
            tr, dl, sk = simulate(merge_signals([sigs[p] for p in parts]), sc)
            m = segment_metrics(tr, dl, segments)
            R["variants"].setdefault(name, {})[sc] = m
            if sc == "base":
                R["skipped"][name] = sk
            reg.trial(eid, f"{name}/{sc}", {"engines": parts, "scenario": sc}, "IS+VALIDATION",
                      {k: m[k] for k in ("IS", "VALIDATION")})
        log.info("%s done (%.0fs)", name, time.time() - t0)

    # matched random-entry benchmark: same signal dates and counts, stocks drawn from the v2 pool
    pool: dict[str, list] = {}
    for sid, f in feats.items():
        el = data.eligible[sid].set_index("date")["eligible"]
        ok = f[f["date"].map(el).fillna(False).astype(bool) & f["atr_raw"].notna()
               & (f["date"] >= start) & (f["date"] <= end)]
        for d, c, a in zip(ok["date"], ok["close"], ok["atr_raw"]):
            pool.setdefault(d, []).append((sid, float(c), float(a)))
    rng = np.random.default_rng(20261203)
    R["random"] = {}
    for name in PRIMARY:
        template = sigs[name]
        dist = {"IS": [], "VALIDATION": []}
        for i in range(args.random):
            rs = {}
            for d, lst in template.items():
                cand = pool.get(d, [])
                k = min(len(lst), len(cand))
                for j in rng.choice(len(cand), size=k, replace=False) if k else []:
                    sid, c, a = cand[j]
                    rs.setdefault(d, []).append({"stock_id": sid, "sleeve": "satellite", "engine": name,
                                                 "signal_date": d, "close": c, "atr": a})
            tr, dl, _ = simulate(rs)
            m = segment_metrics(tr, dl, segments)
            for seg in dist:
                dist[seg].append(m[seg])
            reg.trial(eid, f"random_{name}#{i + 1}", {"template": name, "draw": i + 1}, "IS+VALIDATION",
                      {k: m[k] for k in ("IS", "VALIDATION")})
        R["random"][name] = {}
        for seg in dist:
            out = {}
            for k in ("aggregate_r", "sharpe", "cagr", "max_drawdown"):
                s = R["variants"][name]["base"][seg].get(k)
                vals = np.array([x.get(k) for x in dist[seg] if x.get(k) is not None], float)
                vals = vals[~np.isnan(vals)]
                if s is None or (isinstance(s, float) and math.isnan(s)) or not len(vals):
                    continue
                worse = (vals >= s).sum() if k != "max_drawdown" else (vals <= s).sum()
                out[k] = {"strategy": s, "random_median": float(np.median(vals)),
                          "random_p05": float(np.percentile(vals, 5)), "random_p95": float(np.percentile(vals, 95)),
                          "p_value_one_sided": float((worse + 1) / (len(vals) + 1))}
            R["random"][name][seg] = out
        log.info("random %s done (%.0fs)", name, time.time() - t0)

    pvals = {f"H-{n}": R["random"][n]["IS"].get("aggregate_r", {}).get("p_value_one_sided", 1.0) for n in PRIMARY}
    R["holm"] = holm(pvals)
    idx = db.read_sql("SELECT index_id, date, value FROM benchmark_index")
    R["benchmark"] = {i: {seg: pf.benchmark_metrics(g, *segments[seg]) for seg in ("IS", "VALIDATION")}
                      for i, g in idx.groupby("index_id")}
    gates = {}
    for n in PRIMARY:
        b, s = R["variants"][n]["base"], R["variants"][n]["stress"]
        agg = lambda m: m.get("aggregate_r") if m.get("aggregate_r") is not None else -math.inf  # noqa: E731
        gates[n] = {"G1_IS_aggregate_R_gt_0": agg(b["IS"]) > 0,
                    "G2_VAL_aggregate_R_gt_0": agg(b["VALIDATION"]) > 0,
                    "G3_holm_significant": bool(R["holm"][f"H-{n}"]["reject_null"]),
                    "G4_min_trades": all((b[seg].get("trades") or 0) >= GATE_MIN_TRADES[seg] for seg in GATE_MIN_TRADES),
                    "G5_stress_IS_aggregate_R_ge_0": agg(s["IS"]) >= 0}
        gates[n]["candidate_for_OOS"] = all(gates[n].values())
    R["gates"] = gates
    R["seconds"] = time.time() - t0
    R["total_trials_in_registry"] = reg.total_trials()
    reg.finish(eid, {"gates": gates, "holm": R["holm"]})
    (ROOT / "reports" / f"{args.out}.json").write_text(json.dumps(clean(R), ensure_ascii=False, indent=1, default=str),
                                                       encoding="utf-8")
    write_report(R, ROOT / "reports" / f"{args.out}.md")
    log.info("v2-2 done in %.0f s", R["seconds"])
    return 0


def f(x, d=3):
    return "—" if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))) else (
        f"{x:,}" if isinstance(x, (int, np.integer)) else f"{x:.{d}f}")


def pct(x):
    return "—" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{100 * x:.1f}%"


def write_report(R: dict, path: Path) -> None:
    sg = R["segments"]
    L = ["# v2-2 衛星引擎結果（自動產生）", "",
         f"- 預先登記：`{PREREG}`；股票數 {R['universe']}；排除 {sum(len(v) for v in R['excluded'].values())} 檔",
         f"- In-Sample {sg['IS'][0]} ~ {sg['IS'][1]}；Validation {sg['VALIDATION'][0]} ~ {sg['VALIDATION'][1]}；"
         f"OOS {sg['OOS'][0]} ~ {sg['OOS'][1]} **封存，未載入**",
         f"- 大盤狀態天數：{R['tilt_days']}；實驗登記表試驗總數 {R['total_trials_in_registry']}；執行 {R['seconds'] / 60:.1f} 分鐘",
         "- **Validation 對 v2 不是乾淨的樣本外**（規則在看過舊策略結果後訂定）；最終檢驗只在 OOS。", ""]
    cols = [("trades", "交易數", f), ("win_rate", "勝率", pct), ("profit_factor", "PF", f), ("expectancy_r", "平均R", f),
            ("aggregate_r", "彙總R", f), ("median_r", "中位數R", f), ("cagr", "年化", pct), ("sharpe", "Sharpe", f),
            ("max_drawdown", "MDD", pct), ("exposure_mean", "平均曝險", pct)]
    for seg, nm in (("IS", "In-Sample"), ("VALIDATION", "Validation")):
        L += [f"## {nm}（基準成本）", "", "| 變體 | " + " | ".join(c[1] for c in cols) + " |", "|---|" + "---|" * len(cols)]
        for v, sc in R["variants"].items():
            m = sc["base"][seg]
            L.append(f"| {v} | " + " | ".join(fn(m.get(k)) for k, _, fn in cols) + " |")
        for i, bm in R["benchmark"].items():
            m = bm[seg]
            L.append(f"| {i} 報酬指數 | — | — | — | — | — | — | {pct(m.get('cagr'))} | {f(m.get('sharpe'))} | "
                     f"{pct(m.get('max_drawdown'))} | 100% |")
        L.append("")
    L += ["## 成本敏感度（彙總 R）", "", "| 變體 | 情境 | IS | Validation |", "|---|---|---|---|"]
    for v, sc in R["variants"].items():
        for s, m in sc.items():
            L.append(f"| {v} | {s} | {f(m['IS'].get('aggregate_r'))} | {f(m['VALIDATION'].get('aggregate_r'))} |")
    L += ["", "## 隨機選股基準（基準成本）", "", "| 引擎 | 區段 | 指標 | 策略 | 隨機中位數 | 隨機 5%–95% | 單尾 p |", "|---|---|---|---|---|---|---|"]
    for n, segs in R["random"].items():
        for seg, ms in segs.items():
            for k, x in ms.items():
                L.append(f"| {n} | {seg} | {k} | {f(x['strategy'])} | {f(x['random_median'])} | "
                         f"{f(x['random_p05'])} ~ {f(x['random_p95'])} | {f(x['p_value_one_sided'])} |")
    L += ["", "## Holm（In-Sample，彙總 R）", "", "| 假設 | p | 門檻 | 拒絕虛無假設 |", "|---|---|---|---|"]
    L += [f"| {k} | {f(v['p'])} | {f(v['threshold'], 4)} | {'是' if v['reject_null'] else '否'} |" for k, v in R["holm"].items()]
    L += ["", "## 進入 OOS 的門檻（預先登記 §7）", "", "| 引擎 | G1 IS 彙總R>0 | G2 Val 彙總R>0 | G3 Holm | G4 筆數 | G5 壓力 IS | 候選 |",
          "|---|---|---|---|---|---|---|"]
    ok = lambda b: "✅" if b else "❌"  # noqa: E731
    for n, g in R["gates"].items():
        L.append(f"| {n} | " + " | ".join(ok(x) for x in g.values()) + " |")
    L += ["", "## 逐年（基準成本，報酬／最大回撤）", "", "| 年 | " + " | ".join(R["variants"]) + " |", "|---|" + "---|" * len(R["variants"])]
    years = sorted({y for sc in R["variants"].values() for y in sc["base"]["years"]})
    for y in years:
        L.append(f"| {y} | " + " | ".join(
            (lambda m: f"{pct(m['return'])}／{pct(m['max_drawdown'])}" if m else "—")(sc["base"]["years"].get(y))
            for sc in R["variants"].values()) + " |")
    L += ["", "## 未成交原因（基準成本，前 8 名）", ""]
    for v, sk in R["skipped"].items():
        top = sorted(sk.items(), key=lambda kv: -kv[1])[:8]
        L.append(f"- {v}：" + "、".join(f"{k} {n}" for k, n in top))
    path.write_text("\n".join(L) + "\n", encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
