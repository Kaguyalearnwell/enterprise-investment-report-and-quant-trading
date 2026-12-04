"""v2-3 signal diagnostic (docs/v2_3_report.md §4 option A). READ-ONLY, IN-SAMPLE ONLY.

    python scripts/v2_3_signal_diagnostic.py [--out v2_3_signal_diagnostic] [--sample-dates D1 D2 D3] [--stocks ...]

- Prices are loaded only up to the In-Sample end (2022-02-18); fundamentals and PER/PBR rows dated after it are
  dropped right after loading. Validation and OOS data are never read.
- Nothing is written to the database (no migrations, no experiment registry): only reports/<out>.md and .json.
- No rule of the locked v2-3 engine is changed. Every signal examined here is listed in the report, so that a later
  v2-3b pre-registration can disclose how many ideas were looked at.

Checks (user request 2026-12-03):
  1. composite and the five inputs (roe, operating_margin, revenue_yoy, earnings_yield, fcf_yield): In-Sample deciles
     of the next-period return and rank IC; earnings_yield x revenue_yoy tercile grid (cyclical-peak interaction)
  2. the top 10 candidates on 2-3 decision dates with their raw inputs (per, pbr, equity, mcap, fcf_yield, roe,
     revenue_yoy) and a whole-panel unit/sign sanity summary
  3. official industry (security_master) of the 70 v2-3 holdings; deciles with and without strong-cyclical and
     construction industries
  4. pure quality (ROE + operating margin, no P/E) and multi-year profitability (3y/5y average ROE, minimum ROE,
     stability, 3y operating margin, ROE peak gap)
"""
from __future__ import annotations

import argparse
import bisect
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
from backend.experiments.registry import clean  # noqa: E402
from backend.research.financial_metrics import metrics_from_quarterly  # noqa: E402
from backend.v2.config import load_v2_config  # noqa: E402
from backend.v2.core import (  # noqa: E402
    ENTRY_TOP,
    Fundamentals,
    decision_dates,
    is_financial,
    score,
)
from backend.v2.data import load  # noqa: E402
from backend.v2.signal_diag import (  # noqa: E402
    MONO_IC_T,
    MONO_RHO,
    MONO_SPREAD_T,
    add_excess,
    decile_stats,
    forward_return,
    industry_group,
    long_horizon,
    member_excess,
    tercile_grid,
)

log = logging.getLogger("v2_3_diag")
FUNNEL = ("composite", "quality", "growth", "value", "roe", "operating_margin", "revenue_yoy", "earnings_yield",
          "fcf_yield")
LONG = ("quality", "roe_avg_3y", "roe_min_3y", "roe_avg_5y", "roe_stability_12q", "opm_3y", "quality_long",
        "roe_peak_gap")
INPUTS = ("roe", "operating_margin", "revenue_yoy", "earnings_yield", "fcf_yield", "cfo_ttm", "cfo_to_net_income",
          "gross_margin", "gross_margin_prev_ttm")
MIN_N = {"decile": 50, "grid": 30, "group_grid": 18, "group_ic": 20}   # overridable for smoke tests
HORIZON = 63                                   # fixed horizon in trading days (about one quarter), secondary view


def extras(fund: Fundamentals, sid: str, d: str) -> dict:
    """Raw inputs behind the funnel row (for the eyeball check) plus multi-year profitability."""
    q = fund.q[sid]
    qa = q[q["available"] <= d]
    m = metrics_from_quarterly(qa, sid, d)
    v = fund.val[sid]
    i = bisect.bisect_right(v["date"].tolist(), d) - 1
    per, pbr = (float(v["per"].iloc[i]), float(v["pbr"].iloc[i])) if i >= 0 else (math.nan, math.nan)
    equity = float(qa["b_EquityAttributableToOwnersOfParent"].iloc[-1])
    mcap = pbr * equity if pbr > 0 and equity > 0 else math.nan
    ni = m.get("net_income_parent_ttm", math.nan)
    mcap_per = per * ni if per and per > 0 and ni == ni and ni > 0 else math.nan
    return {"per": per, "pbr": pbr, "equity": equity, "mcap": mcap, "mcap_per": mcap_per,
            "mcap_ratio": mcap / mcap_per if mcap == mcap and mcap_per == mcap_per else math.nan,
            "ni_parent_ttm": ni, "capex_ttm": m.get("capex_ttm"), "fcf_ttm": m.get("fcf_ttm"),
            "latest_period": m.get("latest_period"), **long_horizon(qa)}


def build_panel(db, cfg, start, is_end, stock_ids):
    data = load(db, cfg, start, is_end, stock_ids)
    days = data.days
    assert days[-1] <= is_end, "loaded beyond the In-Sample end"
    nonfin = [s for s in data.bars if not is_financial(data.meta.get(s, {}).get("industry"))]
    fund = Fundamentals(db, nonfin)
    for s in list(fund.q):                                   # drop everything published after the In-Sample end
        fund.q[s] = fund.q[s][fund.q[s]["available"] <= is_end]
    for s in list(fund.val):
        fund.val[s] = fund.val[s][fund.val[s]["date"] <= is_end].reset_index(drop=True)
    elig = {s: data.eligible[s].set_index("date")["eligible"] for s in nonfin}
    adj = {s: data.features[s].set_index("date")[["adj_open", "adj_close"]].sort_index() for s in nonfin
           if s in data.features}
    ddates = [d for d in decision_dates(days, start, is_end) if days.index(d) + 1 < len(days)]
    execs = [days[days.index(d) + 1] for d in ddates]
    frames = []
    for k, d in enumerate(ddates):
        pool = [s for s in nonfin if bool(elig[s].get(d, False))]
        rows = {}
        for sid in pool:
            r = fund.row(sid, d)
            if r is not None:
                rows[sid] = {**r, **extras(fund, sid, d)}
        if not rows:
            log.info("%s: no stock with complete data", d)
            continue
        t = score(pd.DataFrame.from_dict(rows, orient="index"))
        e = execs[k]
        nxt = execs[k + 1] if k + 1 < len(execs) else None
        ie = days.index(e)
        fixed = days[ie + HORIZON] if ie + HORIZON < len(days) else None
        t["ret_next"] = [forward_return(adj.get(s), e, nxt, is_end) for s in t.index]
        t["ret_63d"] = [forward_return(adj.get(s), e, fixed, is_end) for s in t.index]
        t["date"], t["exec"], t["exit_next"] = d, e, nxt or is_end
        t["close"] = [data.bars[s][d].close if d in data.bars.get(s, {}) else math.nan for s in t.index]
        t["name"] = [data.meta.get(s, {}).get("name") for s in t.index]
        t["industry"] = [data.meta.get(s, {}).get("industry") for s in t.index]
        frames.append(t.rename_axis("stock_id").reset_index())
        log.info("%s: %d stocks with complete data", d, len(t))
    p = pd.concat(frames, ignore_index=True)
    p["group"] = p["industry"].map(industry_group)
    p["peak_combo"] = (p.groupby("date")["earnings_yield"].rank(pct=True)
                       + p.groupby("date")["revenue_yoy"].rank(pct=True)) / 2
    p["quality_long"] = (p.groupby("date")["roe_avg_3y"].rank(pct=True)
                         + p.groupby("date")["opm_3y"].rank(pct=True)) / 2
    p["factor_pick"] = p["floor"] & (p["composite_pct"] >= ENTRY_TOP)
    for r in ("ret_next", "ret_63d"):
        p = add_excess(p, r, f"x_{r}")
    return p, data, ddates


def rescore(p: pd.DataFrame) -> pd.DataFrame:
    """Percentiles and composite recomputed within a sub-pool (same locked weights), excess vs the sub-pool."""
    out = []
    for _, g in p.groupby("date"):
        s = score(g.drop(columns=["quality", "growth", "value", "composite", "composite_pct", "floor"]).set_index("stock_id"))
        out.append(s.reset_index())
    q = pd.concat(out, ignore_index=True)
    q["factor_pick"] = q["floor"] & (q["composite_pct"] >= ENTRY_TOP)
    for r in ("ret_next", "ret_63d"):
        q = add_excess(q, r, f"x_{r}")
    return q


def holdings_by_industry(db, is_end) -> dict:
    path = ROOT / "reports" / "v2_3_results.json"
    if not path.exists():
        return {"error": "reports/v2_3_results.json not found"}
    h = pd.DataFrame(json.loads(path.read_text(encoding="utf-8"))["holdings_log"])
    ids = sorted(h["stock_id"].unique())
    m = db.read_sql(f"SELECT stock_id, stock_name, industry_category FROM security_master WHERE stock_id IN "
                    f"({','.join('?' * len(ids))})", ids).set_index("stock_id")
    h["name"] = h["stock_id"].map(m["stock_name"])
    h["industry"] = h["stock_id"].map(m["industry_category"])
    h["group"] = h["industry"].map(industry_group)
    h["segment"] = np.where(h["entry_date"] <= is_end, "IS", "VALIDATION")

    def summary(g, total):
        r = g["return_pct"]
        return {"n": int(len(r)), "share": float(len(r) / total), "mean": float(r.mean()), "median": float(r.median()),
                "win_rate": float((r > 0).mean()), "worst": float(r.min()), "best": float(r.max())}
    his = h[h["segment"] == "IS"]
    return {"by_group": {k: summary(g, len(h)) for k, g in h.groupby("group")},
            "by_group_is_only": {k: summary(g, len(his)) for k, g in his.groupby("group")},
            "by_industry": {k: summary(g, len(h)) for k, g in h.groupby(h["industry"].fillna("（無分類）"))},
            "rows": h[["stock_id", "name", "industry", "group", "segment", "entry_date", "return_pct"]].to_dict("records")}


def sanity(p: pd.DataFrame) -> dict:
    cols = ("per", "pbr", "equity", "mcap", "mcap_ratio", "earnings_yield", "fcf_yield", "roe", "operating_margin",
            "revenue_yoy", "capex_ttm", "cfo_to_net_income")
    q = {c: {k: float(v) for k, v in p[c].quantile([0.01, 0.5, 0.99]).items()} for c in cols}
    r = p["mcap_ratio"].dropna()
    return {"quantiles": q, "rows": int(len(p)),
            "mcap_ratio_outside_0.67_1.5": float(((r < 0.67) | (r > 1.5)).mean()) if len(r) else None,
            "capex_negative_share": float((p["capex_ttm"] < 0).mean()),
            "fcf_yield_gt_0.5": int((p["fcf_yield"] > 0.5).sum()), "revenue_yoy_gt_3": int((p["revenue_yoy"] > 3).sum()),
            "roe_gt_1": int((p["roe"] > 1).sum()), "per_le_0_in_panel": int((p["per"] <= 0).sum())}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="v2_3_signal_diagnostic")
    ap.add_argument("--sample-dates", nargs="*")
    ap.add_argument("--stocks", nargs="*")
    ap.add_argument("--holdings-only", action="store_true",
                    help="only section 3 (official industries of the v2-3 holdings): fast, no price loading")
    ap.add_argument("--min-n", type=int, help="smoke tests only: minimum stocks per date for deciles")
    args = ap.parse_args()
    if args.min_n:
        MIN_N.update(decile=args.min_n, grid=args.min_n, group_grid=args.min_n, group_ic=args.min_n)
    setup_logging()
    t0 = time.time()
    db = DatabaseManager(get_settings().db_path)               # read only: no initialize(), no registry
    legacy, cfg = load_config(), load_v2_config()
    last = db.read_sql("SELECT MAX(date) d FROM daily_prices_raw").d[0]
    days_all = db.get_trading_days("2015-01-01", last, as_of=last)
    sp = legacy["split"]
    seg = pf.split_segments(days_all, (sp["in_sample"], sp["validation"], sp["out_of_sample"]), sp["embargo_bars"])
    start, is_end = seg["IS"]
    log.info("In-Sample %s ~ %s only (Validation and OOS are not loaded)", start, is_end)
    if args.holdings_only:
        H = holdings_by_industry(db, is_end)
        if "error" in H:
            log.error("%s: restore it with  git restore reports/v2_3_results.json", H["error"])
            return 1
        out = ROOT / "reports" / f"{args.out}_holdings"
        out.with_suffix(".json").write_text(json.dumps(clean(H), ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        out.with_suffix(".md").write_text("\n".join(["# v2-3 持股的正式產業（唯讀，自動產生）", ""] + holdings_lines(H)) + "\n",
                                          encoding="utf-8")
        log.info("wrote %s.md / .json", out)
        return 0
    p, data, ddates = build_panel(db, cfg, start, is_end, args.stocks)
    log.info("panel: %d rows over %d decision dates (%.0fs)", len(p), p["date"].nunique(), time.time() - t0)

    R: dict = {"min_n": dict(MIN_N), "in_sample": [start, is_end], "decision_dates": sorted(p["date"].unique()), "rows": int(len(p)),
               "rule": {"ic_t": MONO_IC_T, "spread_t": MONO_SPREAD_T, "rho": MONO_RHO}, "horizon_fixed_days": HORIZON}
    # 1. funnel inputs
    R["funnel"] = {h: {s: decile_stats(p, s, f"x_{h}", MIN_N["decile"]) for s in FUNNEL} for h in ("ret_next", "ret_63d")}
    R["floor"] = {h: {"pass": member_excess(p, p["floor"], f"x_{h}"), "fail": member_excess(p, ~p["floor"], f"x_{h}"),
                      "factor_pick": member_excess(p, p["factor_pick"], f"x_{h}")} for h in ("ret_next", "ret_63d")}
    R["peak"] = {"grid_ey_by_yoy": tercile_grid(p, "earnings_yield", "revenue_yoy", "x_ret_next", MIN_N["grid"]),
                 "peak_combo": decile_stats(p, "peak_combo", "x_ret_next", MIN_N["decile"]),
                 "grid_by_group": {g: tercile_grid(p[p["group"] == g], "earnings_yield", "revenue_yoy", "x_ret_next",
                                                   MIN_N["group_grid"]) for g in ("cyclical", "construction", "other")}}
    # 2. sample candidates + sanity
    sd = args.sample_dates or [R["decision_dates"][0], R["decision_dates"][len(R["decision_dates"]) // 2],
                               R["decision_dates"][-1]]
    show = ["stock_id", "name", "industry", "close", "per", "pbr", "equity", "mcap", "mcap_per", "mcap_ratio",
            "ni_parent_ttm", "fcf_ttm", "capex_ttm", "fcf_yield", "earnings_yield", "roe", "revenue_yoy",
            "operating_margin", "composite_pct", "floor", "latest_period"]
    R["samples"] = {d: p[(p["date"] == d) & p["floor"]].sort_values("composite_pct", ascending=False).head(10)[show]
                    .to_dict("records") for d in sd if d in set(p["date"])}
    R["sanity"] = sanity(p)
    # 3. industries
    R["holdings"] = holdings_by_industry(db, is_end)
    R["pool_groups"] = {g: float(n) for g, n in p.groupby("group").size().div(p["date"].nunique()).items()}
    sub = rescore(p[p["group"] == "other"])
    R["ex_cyclical"] = {"full": {"composite": R["funnel"]["ret_next"]["composite"],
                                 "factor_pick": R["floor"]["ret_next"]["factor_pick"]},
                        "excluded": {"composite": decile_stats(sub, "composite", "x_ret_next", MIN_N["decile"]),
                                     "factor_pick": member_excess(sub, sub["factor_pick"], "x_ret_next")},
                        "composite_ic_by_group": {g: decile_stats(p[p["group"] == g], "composite", "x_ret_next", MIN_N["group_ic"])
                                                  for g in ("cyclical", "construction", "other")}}
    # 4. quality / long horizon
    R["long"] = {h: {s: decile_stats(p, s, f"x_{h}", MIN_N["decile"]) for s in LONG} for h in ("ret_next", "ret_63d")}
    R["long_coverage"] = {s: float(p[s].notna().mean()) for s in LONG}
    R["signals_examined"] = sorted(set(FUNNEL) | set(LONG) | {"peak_combo", "floor", "factor_pick"})
    R["seconds"] = time.time() - t0
    (ROOT / "reports" / f"{args.out}.json").write_text(json.dumps(clean(R), ensure_ascii=False, indent=1, default=str),
                                                       encoding="utf-8")
    write_report(R, ROOT / "reports" / f"{args.out}.md")
    log.info("diagnostic done in %.0f s", R["seconds"])
    return 0


# ---- report ------------------------------------------------------------------------------------------------------
def tx(x):
    return "—" if x is None or (isinstance(x, float) and not math.isfinite(x)) or x == "" else str(x)


def pc(x, d=1):
    return "—" if x is None or (isinstance(x, float) and not math.isfinite(x)) else f"{100 * x:.{d}f}%"


def fx(x, d=2):
    return "—" if x is None or (isinstance(x, float) and not math.isfinite(x)) else f"{x:.{d}f}"


def yi(x):                                                   # NT$ -> 億
    return "—" if x is None or (isinstance(x, float) and not math.isfinite(x)) else f"{x / 1e8:,.1f}"


NAMES = {"composite": "綜合分數", "quality": "品質（ROE＋營益率）", "growth": "成長", "value": "估值", "roe": "ROE",
         "operating_margin": "營業利益率", "revenue_yoy": "營收年增", "earnings_yield": "盈餘殖利率（1/PER）",
         "fcf_yield": "FCF 殖利率", "roe_avg_3y": "3 年平均 ROE", "roe_min_3y": "3 年最低 ROE", "roe_avg_5y": "5 年平均 ROE",
         "roe_stability_12q": "ROE 穩定度（12 季）", "opm_3y": "3 年營益率", "quality_long": "長期品質（3 年 ROE＋3 年營益率）",
         "roe_peak_gap": "ROE 高峰差（今年 − 前兩年）", "peak_combo": "山頂組合（盈餘殖利率＋營收年增）"}


def decile_table(rows: dict) -> list[str]:
    L = ["| 指標 | 日期數 | 平均檔數 | IC 平均 | IC t | IC>0 | " + " | ".join(f"D{i}" for i in range(1, 11))
         + " | D10−D1 | t | 單調ρ | 單調正向 |", "|---|" + "---|" * 18]
    for s, r in rows.items():
        if not r.get("n_dates"):
            L.append(f"| {NAMES.get(s, s)} | 0 | — |" + " — |" * 16)
            continue
        L.append(f"| {NAMES.get(s, s)} | {r['n_dates']} | {r['avg_n']:.0f} | {fx(r['ic_mean'], 3)} | {fx(r['ic_t'])} | "
                 f"{pc(r['ic_positive'], 0)} | " + " | ".join(pc(x) for x in r["deciles"])
                 + f" | {pc(r['spread'])} | {fx(r['spread_t'])} | {fx(r['monotonic_rho'])} | "
                 f"{'✅' if r['monotonic_positive'] else '—'} |")
    return L


def holdings_lines(H: dict) -> list[str]:
    L: list[str] = []
    if "error" in H:
        L.append(f"- {H['error']}")
    else:
        L += ["強循環＝產業名稱含「" + "、".join(("航運", "鋼鐵", "塑膠", "化學", "橡膠", "水泥", "玻璃陶瓷", "造紙", "油電燃氣"))
              + "」；營建＝「建材營造」。分組在看到分類結果前寫定。記憶體在半導體業、面板在光電業，正式分類無法分出，另列不改類。"
              "Validation 進場的 15 筆只是把已公布的 `v2_3_results` 重新分組，沒有新的 Validation 計算。", "",
              "| 組 | 筆數 | 占該範圍 | 平均報酬 | 中位數 | 勝率 | 最差 | 最好 |", "|---|---|---|---|---|---|---|---|"]
        for scope, key in (("全部 70 筆", "by_group"), ("只看 In-Sample 進場", "by_group_is_only")):
            for k, x in H[key].items():
                L.append(f"| {scope}：{k} | {x['n']} | {pc(x['share'])} | {pc(x['mean'])} | {pc(x['median'])} | "
                         f"{pc(x['win_rate'], 0)} | {pc(x['worst'])} | {pc(x['best'])} |")
        L += ["", "| 正式產業 | 筆數 | 平均報酬 | 中位數 | 勝率 |", "|---|---|---|---|---|"]
        for k, x in sorted(H["by_industry"].items(), key=lambda kv: -kv[1]["n"]):
            L.append(f"| {k} | {x['n']} | {pc(x['mean'])} | {pc(x['median'])} | {pc(x['win_rate'], 0)} |")
        L += ["", "<details><summary>70 筆持股的正式產業</summary>", "", "| 代號 | 名稱 | 產業 | 組 | 區段 | 進場 | 報酬 |",
              "|---|---|---|---|---|---|---|"]
        L += [f"| {r['stock_id']} | {tx(r.get('name'))} | {tx(r.get('industry'))} | {r['group']} | {r['segment']} | "
              f"{r['entry_date']} | {pc(r['return_pct'])} |" for r in H["rows"]]
        L += ["", "</details>"]
    return L


def write_report(R: dict, path: Path) -> None:
    a, b = R["in_sample"]
    L = ["# v2-3 訊號診斷（唯讀，只用 In-Sample；自動產生）", "",
         f"- 區段：In-Sample {a} ~ {b}。**Validation 與 OOS 沒有載入**；決算日之後公布的財報與本益比在載入後即刪除。",
         f"- 決策日 {len(R['decision_dates'])} 個、面板 {R['rows']:,} 列；資料庫只讀、不寫入實驗登記表；執行 {R['seconds'] / 60:.1f} 分鐘。",
         "- 報酬：決策日次一交易日開盤進場，到下一個執行日開盤（「到下次再平衡」，不重疊，主要）；另列固定 "
         f"{R['horizon_fixed_days']} 個交易日（約一季，相鄰決策日會重疊，t 值偏高）。最後一批截在 In-Sample 最後一天；停牌或下市以最後收盤計。",
         "- 一律用**超額報酬**＝個股報酬 − 同一決策日股票池等權平均。D10 = 指標最高的一組（漏斗偏好的方向）。",
         f"- 事先寫定的「單調正向」標準：IC t ≥ {R['rule']['ic_t']}、D10−D1 t ≥ {R['rule']['spread_t']}、"
         f"10 組平均與組別的 Spearman ρ ≥ {R['rule']['rho']}。",
         "- 這是**探索性**分析：任何依此設計的新策略（v2-3b）都必須另立預先登記，並揭露這裡看過的全部指標：",
         "  " + "、".join(f"`{s}`" for s in R["signals_examined"]), ""]

    L += ["## 1. 綜合分數與子指標（到下次再平衡的超額報酬）", ""] + decile_table(R["funnel"]["ret_next"])
    L += ["", f"### 1a. 固定 {R['horizon_fixed_days']} 個交易日", ""] + decile_table(R["funnel"]["ret_63d"])
    L += ["", "### 1b. 底線與實際選股", "", "| 組 | 期間 | 日期數 | 平均檔數 | 平均超額 | t |", "|---|---|---|---|---|---|"]
    for h, nm in (("ret_next", "到下次再平衡"), ("ret_63d", f"{R['horizon_fixed_days']} 日")):
        for k, lab in (("pass", "通過底線"), ("fail", "未通過底線"), ("factor_pick", "底線＋前 10%（因子診斷成分）")):
            x = R["floor"][h][k]
            L.append(f"| {lab} | {nm} | {x['n_dates']} | {x['avg_members']:.0f} | {pc(x['mean'], 2)} | {fx(x['t'])} |")
    g = R["peak"]["grid_ey_by_yoy"]
    L += ["", "### 1c. 山頂交互作用：盈餘殖利率 × 營收年增（三分位，平均超額報酬，到下次再平衡）", "",
          "| 盈餘殖利率＼營收年增 | 低 | 中 | 高 |", "|---|---|---|---|"]
    L += [f"| {lab} | " + " | ".join(pc(x, 2) for x in g[i]) + " |" for i, lab in enumerate(("低（本益比高）", "中", "高（本益比低）"))]
    L += ["", f"依產業組別（每組每日至少 {R['min_n']['group_grid']} 檔才計入）：", ""]
    for grp, gg in R["peak"]["grid_by_group"].items():
        L.append(f"- {grp}：高殖利率×高成長 {pc(gg[2][2], 2)}；高殖利率×低成長 {pc(gg[2][0], 2)}；"
                 f"低殖利率×高成長 {pc(gg[0][2], 2)}")
    L += ["", ""] + decile_table({"peak_combo": R["peak"]["peak_combo"]})

    L += ["", "## 2. 原始數值抽樣核對（通過底線、依綜合分數排序的前 10 名，即當日買進候選順序）", "",
          "金額單位：億元。`市值` = PBR × 母公司權益；`市值(PER)` = PER × 近四季母公司淨利；兩者比值應接近 1。"
          "`資本支出` 為正值代表現金流出（`FCF = CFO − 資本支出`）。", ""]
    for d, rows in R["samples"].items():
        L += [f"### {d}", "", "| 代號 | 名稱 | 產業 | 收盤 | PER | PBR | 權益 | 市值 | 市值(PER) | 比值 | 淨利TTM | FCF | 資本支出 "
              "| FCF殖利率 | 盈餘殖利率 | ROE | 營收年增 | 營益率 | 分數 | 最新財報 |", "|---|" + "---|" * 19]
        for r in rows:
            L.append(f"| {r['stock_id']} | {tx(r.get('name'))} | {tx(r.get('industry'))} | {fx(r['close'])} | "
                     f"{fx(r['per'])} | {fx(r['pbr'])} | {yi(r['equity'])} | {yi(r['mcap'])} | {yi(r['mcap_per'])} | "
                     f"{fx(r['mcap_ratio'])} | {yi(r['ni_parent_ttm'])} | {yi(r['fcf_ttm'])} | {yi(r['capex_ttm'])} | "
                     f"{pc(r['fcf_yield'])} | {pc(r['earnings_yield'])} | {pc(r['roe'])} | {pc(r['revenue_yoy'])} | "
                     f"{pc(r['operating_margin'])} | {fx(r['composite_pct'])} | {tx(r.get('latest_period'))} |")
        L.append("")
    s = R["sanity"]
    L += ["### 全面板健全性", "", f"- 面板列數 {s['rows']:,}；市值比值（PBR×權益 ÷ PER×淨利）落在 0.67–1.5 之外的比例 "
          f"{pc(s['mcap_ratio_outside_0.67_1.5'])}；資本支出為負（方向可能相反）的比例 {pc(s['capex_negative_share'])}",
          f"- FCF 殖利率 > 50%：{s['fcf_yield_gt_0.5']} 列；營收年增 > 300%：{s['revenue_yoy_gt_3']} 列；ROE > 100%："
          f"{s['roe_gt_1']} 列；PER ≤ 0 卻在面板中：{s['per_le_0_in_panel']} 列（應為 0）", "",
          "| 欄位 | 1% | 中位數 | 99% |", "|---|---|---|---|"]
    for c, q in s["quantiles"].items():
        v = list(q.values())
        f_ = yi if c in ("equity", "mcap", "capex_ttm") else (fx if c in ("per", "pbr", "mcap_ratio", "cfo_to_net_income") else pc)
        L.append(f"| {c} | " + " | ".join(f_(x) for x in v) + " |")

    H = R["holdings"]
    L += ["", "## 3. 產業（`security_master` 正式分類）", ""]
    L += holdings_lines(H)
    L += ["", "每個決策日股票池平均檔數（資料完整）：" + "、".join(f"{k} {v:.0f}" for k, v in R["pool_groups"].items()), "",
          "### 排除強循環與營建後（分數在剩下的股票中重算，權重不變）", "", "| 範圍 | 綜合分數 IC | IC t | D10−D1 | t | 單調ρ | 底線＋前10% 平均超額 | t |",
          "|---|---|---|---|---|---|---|---|"]
    for k, lab in (("full", "全部"), ("excluded", "排除強循環＋營建")):
        c, fp = R["ex_cyclical"][k]["composite"], R["ex_cyclical"][k]["factor_pick"]
        L.append(f"| {lab} | {fx(c.get('ic_mean'), 3)} | {fx(c.get('ic_t'))} | {pc(c.get('spread'))} | {fx(c.get('spread_t'))} | "
                 f"{fx(c.get('monotonic_rho'))} | {pc(fp['mean'], 2)} | {fx(fp['t'])} |")
    L += ["", ""] + decile_table({"composite（排除後）": R["ex_cyclical"]["excluded"]["composite"]})
    L += ["", f"各組內部的綜合分數 IC（每組每日至少 {R['min_n']['group_ic']} 檔）：" + "；".join(
        f"{g} {fx(x.get('ic_mean'), 3)}（t {fx(x.get('ic_t'))}，{x.get('n_dates', 0)} 日）"
        for g, x in R["ex_cyclical"]["composite_ic_by_group"].items())]

    L += ["", "## 4. 純品質與長天期獲利（到下次再平衡）", "",
          "覆蓋率（面板中有值的比例）：" + "、".join(f"{NAMES.get(k, k)} {pc(v, 0)}" for k, v in R["long_coverage"].items()),
          "5 年平均 ROE 需要 20 個連續季度，財報自 2013 Q1 起，約 2018 年後才有值。`ROE 高峰差` 若呈**負向**，代表「獲利高於自己近年常態」的公司之後落後，"
          "與山頂假說一致。", ""] + decile_table(R["long"]["ret_next"])
    L += ["", f"### 4a. 固定 {R['horizon_fixed_days']} 個交易日", ""] + decile_table(R["long"]["ret_63d"])
    path.write_text("\n".join(L) + "\n", encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
