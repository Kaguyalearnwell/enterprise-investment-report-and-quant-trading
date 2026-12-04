"""Company research data sheet (Prompt 01 / Prompt 04 data layer). Point in time, no ratings, no target price.

Everything is computed from data that was available at the close of `as_of`:
statements by their statutory availability date, monthly revenue by its availability rule,
dividend policy by its announcement, valuation ratios and prices up to `as_of`.

What this report deliberately does NOT contain:
  * scores or ratings  - the scoring thresholds are the user's decision (pending);
  * a fair value / target price - that needs explicit assumptions from a research process;
  * threshold-based "good/bad" labels - only signs (e.g. negative free cash flow) and each metric's
    position within the company's OWN history are shown.
The reverse DCF answers one question only: which constant growth rate does the current market value imply,
across a grid of discount rates that is labelled as an assumption range, not a recommendation.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

from backend.database.db_manager import DatabaseManager
from backend.research.cycle_peak import hint as cycle_peak_hint
from backend.research.financial_metrics import METRICS, metrics_as_of
from backend.valuation.models import DCFInput, historical_percentile, reverse_dcf_growth

DISCOUNT_RATES = (0.08, 0.09, 0.10, 0.11, 0.12)     # sensitivity range, NOT a recommended rate
TERMINAL_GROWTH = (0.01, 0.02, 0.03)
FORECAST_YEARS = 10
TREND_PERIODS = 12                                  # quarters shown in the trend table
VALUATION_LOOKBACK_YEARS = 10
FINANCIAL_KEYWORDS = ("金融", "保險", "銀行", "證券")


def _nan(x: Any) -> bool:
    return x is None or (isinstance(x, float) and math.isnan(x))


def _clean(x: Any) -> Any:
    if isinstance(x, dict):
        return {k: _clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    if isinstance(x, (np.floating, float)):
        return None if math.isnan(float(x)) or math.isinf(float(x)) else float(x)
    if isinstance(x, np.integer):
        return int(x)
    return x


def trend(db: DatabaseManager, stock_id: str, as_of: str, periods: int = TREND_PERIODS) -> list[dict]:
    """TTM metrics as they were known right after each quarterly report became available."""
    avail = db.read_sql("SELECT period_end, MIN(available_from) a FROM financial_statements WHERE stock_id=? "
                        "AND available_from <= ? GROUP BY period_end ORDER BY period_end", (stock_id, as_of))
    rows = []
    for r in avail.tail(periods).itertuples(index=False):
        m = metrics_as_of(db, stock_id, r.a)
        if m.get("latest_period"):
            rows.append({"period_end": m["latest_period"], "known_from": r.a,
                         **{k: m.get(k) for k in METRICS}, "completeness": m.get("completeness")})
    return rows


def monthly_revenue(db: DatabaseManager, stock_id: str, as_of: str, months: int = 24) -> list[dict]:
    rev = db.revenue_as_of(stock_id, as_of)[["revenue_month", "revenue", "available_from", "availability_basis"]]
    if rev.empty:
        return []
    by_month = dict(zip(rev.revenue_month, rev.revenue))
    out = []
    for r in rev.tail(months).itertuples(index=False):
        y, m = r.revenue_month.split("-")
        prev = by_month.get(f"{int(y) - 1}-{m}")
        ytd = [v for k, v in by_month.items() if k[:4] == y and k <= r.revenue_month]
        ytd_prev = [v for k, v in by_month.items() if k[:4] == str(int(y) - 1) and k[5:] <= m]
        out.append({"month": r.revenue_month, "revenue": r.revenue,
                    "yoy": r.revenue / prev - 1 if prev else None,
                    "ytd_yoy": sum(ytd) / sum(ytd_prev) - 1 if len(ytd_prev) == int(m) and sum(ytd_prev) else None,
                    "available_from": r.available_from, "basis": r.availability_basis})
    return out


def valuation_history(db: DatabaseManager, stock_id: str, as_of: str) -> dict:
    v = db.read_sql("SELECT date, per, pbr, dividend_yield FROM valuation_daily WHERE stock_id=? AND date <= ? "
                    "ORDER BY date", (stock_id, as_of))
    if v.empty:
        return {}
    end = v.date.iloc[-1]                     # the last quote (earlier than as_of for a delisted stock)
    v = v[v.date >= f"{int(end[:4]) - VALUATION_LOOKBACK_YEARS}{end[4:]}"]
    last = v.iloc[-1]
    out = {"date": last.date, "history_from": v.date.iloc[0], "observations": len(v)}
    for k in ("per", "pbr", "dividend_yield"):
        h = v[k].astype(float).tolist()
        cur = float(last[k]) if not _nan(last[k]) else math.nan
        pos = [x for x in h if not _nan(x) and x > 0]
        out[k] = {"current": cur,
                  "percentile": historical_percentile(h, cur) if cur and cur > 0 else None,
                  "min": min(pos) if pos else None, "median": float(np.median(pos)) if pos else None,
                  "max": max(pos) if pos else None}
    return out


def dividends(db: DatabaseManager, stock_id: str, as_of: str, n: int = 8) -> list[dict]:
    d = db.read_sql("SELECT period_label, announcement_date, cash_dividend, stock_dividend, cash_ex_date "
                    "FROM dividend_policy WHERE stock_id=? AND available_from <= ? ORDER BY announcement_date",
                    (stock_id, as_of))
    return d.tail(n).to_dict("records")


def price_as_of(db: DatabaseManager, stock_id: str, as_of: str) -> dict | None:
    p = db.read_sql("SELECT date, close FROM daily_prices_raw WHERE stock_id=? AND date <= ? AND has_price=1 "
                    "ORDER BY date DESC LIMIT 1", (stock_id, as_of))
    return None if p.empty else {"date": p.date[0], "close": float(p.close[0])}


def market_cap_estimates(m: dict, val: dict, equity_parent: float) -> dict:
    """Market value without a share count: PBR x book equity and PER x TTM parent net income (two cross-checks)."""
    pbr = (val.get("pbr") or {}).get("current")
    per = (val.get("per") or {}).get("current")
    by_pbr = pbr * equity_parent if pbr and pbr > 0 and not _nan(equity_parent) else math.nan
    ni = m.get("net_income_parent_ttm")
    by_per = per * ni if per and per > 0 and not _nan(ni) and ni > 0 else math.nan
    return {"by_pbr": by_pbr, "by_per": by_per,
            "relative_gap": abs(by_pbr / by_per - 1) if not (_nan(by_pbr) or _nan(by_per)) else math.nan}


def reverse_dcf_grid(market_cap: float, m: dict) -> dict:
    """Implied constant 10-year growth of revenue (FCF margin held at its TTM level) behind the market value."""
    rev, fcf_margin, net_cash = m.get("revenue_ttm"), m.get("fcf_margin"), m.get("net_cash")
    if _nan(market_cap) or _nan(rev) or _nan(fcf_margin) or fcf_margin <= 0 or _nan(net_cash):
        return {"available": False,
                "reason": "需要正的 TTM 自由現金流、營收與淨現金；缺任何一項就不計算（不補值）"}
    grid = {}
    for tg in TERMINAL_GROWTH:
        for r in DISCOUNT_RATES:
            x = DCFInput(revenue0=rev, growth=[0.0] * FORECAST_YEARS, operating_margin=[fcf_margin] * FORECAST_YEARS,
                         tax_rate=0.0, reinvestment_rate=[0.0] * FORECAST_YEARS, wacc=r, terminal_growth=tg,
                         net_cash=net_cash, shares=1.0)
            g = reverse_dcf_growth(market_cap, x)
            grid[f"{tg}|{r}"] = None if _nan(g) else g
    return {"available": True, "market_cap": market_cap, "revenue_ttm": rev, "fcf_margin_ttm": fcf_margin,
            "net_cash": net_cash, "years": FORECAST_YEARS, "discount_rates": DISCOUNT_RATES,
            "terminal_growth": TERMINAL_GROWTH, "implied_growth": grid}


def build(db: DatabaseManager, stock_id: str, as_of: str) -> dict:
    master = db.read_sql("SELECT * FROM security_master WHERE stock_id=?", (stock_id,))
    if master.empty:
        raise ValueError(f"unknown stock {stock_id}")
    info = master.iloc[0].to_dict()
    financial = any(k in str(info.get("industry_category") or "") for k in FINANCIAL_KEYWORDS)
    m = metrics_as_of(db, stock_id, as_of)
    tr = trend(db, stock_id, as_of)
    val = valuation_history(db, stock_id, as_of)
    bal = db.read_sql("SELECT value FROM financial_statements WHERE stock_id=? AND statement='balance' "
                      "AND item='EquityAttributableToOwnersOfParent' AND available_from <= ? "
                      "ORDER BY period_end DESC LIMIT 1", (stock_id, as_of))
    equity_parent = float(bal.value[0]) if len(bal) else math.nan
    caps = market_cap_estimates(m, val, equity_parent)
    cap = caps["by_pbr"] if not _nan(caps["by_pbr"]) else caps["by_per"]
    facts = []
    if financial:      # deposits/policy reserves are operating items: cash-flow and net-cash signs mean little here
        facts.append("金融業：營業現金流與淨現金的正負號不具一般產業的意義，不列出")
    elif not _nan(m.get("cfo_ttm")) and m["cfo_ttm"] < 0:
        facts.append("TTM 營業現金流為負")
    if not financial and not _nan(m.get("cfo_ttm")) and not _nan(m.get("net_income_parent_ttm")) \
            and m["net_income_parent_ttm"] > 0 and m["cfo_ttm"] < 0:
        facts.append("TTM 淨利為正但營業現金流為負")
    if not financial and not _nan(m.get("fcf_ttm")) and m["fcf_ttm"] < 0:
        facts.append("TTM 自由現金流為負")
    if not financial and not _nan(m.get("net_cash")) and m["net_cash"] < 0:
        facts.append("淨負債（現金少於有息負債）")
    own_history = {}
    for k in ("gross_margin", "operating_margin", "net_margin", "roe", "cfo_to_net_income", "fcf_margin",
              "debt_ratio", "receivables_growth_minus_revenue_growth", "inventory_growth_minus_revenue_growth"):
        h = [r[k] for r in tr if not _nan(r.get(k))]
        cur = m.get(k)
        own_history[k] = {"current": cur, "min": min(h) if h else None, "median": float(np.median(h)) if h else None,
                          "max": max(h) if h else None, "n": len(h),
                          "rank": (sum(1 for x in h if x <= cur) / len(h)) if h and not _nan(cur) else None}
    rep = {
        "stock_id": stock_id, "as_of": as_of, "company": {k: info.get(k) for k in (
            "stock_name", "exchange", "industry_category", "security_type", "listing_date", "delisting_date")},
        "financial_sector": financial, "price": price_as_of(db, stock_id, as_of),
        "metrics": m, "trend": tr, "own_history": own_history, "facts": facts,
        "monthly_revenue": monthly_revenue(db, stock_id, as_of), "dividends": dividends(db, stock_id, as_of),
        "valuation": val, "market_cap": caps,
        "reverse_dcf": ({"available": False, "reason": "金融業的負債是營業資產，不適用自由現金流折現"} if financial
                        else reverse_dcf_grid(cap, m)),
        "cycle_peak": cycle_peak_hint(db, stock_id, as_of, financial),
        "not_included": ["評級分數（打分門檻待使用者決定）", "目標價或合理價（需要研究流程提供並記錄假設）"],
    }
    return _clean(rep)


# ---- markdown -------------------------------------------------------------------------------------------
BASIS = {"create_time": "資料收錄時間", "fallback_rule": "次月 20 日規則"}


def _p(x, d=1):
    return "—" if _nan(x) else f"{100 * x:.{d}f}%"


def _n(x, d=2):
    return "—" if _nan(x) else f"{x:,.{d}f}"


def _bn(x):
    return "—" if _nan(x) else f"{x / 1e8:,.1f}"


def momentum_lines(mo: dict) -> list[str]:
    L = ["### 月營收動能（現況事實描述）", ""]
    if not mo.get("available"):
        return L + [f"- 不提供：{mo.get('reason', '沒有資料')}", ""]
    m3 = mo.get("momentum_3m")
    m3_txt = (f"{_n(m3)}（{'+' if m3 >= 1 else ''}{_p(m3 - 1)}）" if m3 is not None
              else f"—（{mo.get('momentum_reason', '資料不足')}）")
    rng = lambda r: f"{r[0]}～{r[1]}" if r else "—"
    dd = mo.get("drawdown_from_peak")
    L += ["| 項目 | 數值 |", "|---|---|",
          f"| 最新月營收（可取得日） | {mo['latest_month']}：{_bn(mo['latest_revenue'])} 億元（{mo['latest_available_from']}） |",
          f"| 近 3 個月合計 ÷ 前 3 個月合計 | {m3_txt}；{rng(mo.get('last3_months'))} 對 {rng(mo.get('prev3_months'))} |",
          f"| 近 12 個月單月高點 | {mo['peak_month']}：{_bn(mo['peak_revenue'])} 億元"
          f"（視窗內有 {mo['months_in_window']} 個月資料） |",
          f"| 最新月距高點 | {'—' if dd is None else _p(dd)}；相距 {mo['months_since_peak']} 個月 |", "",
          f"- {mo['note']}", ""]
    return L


def cycle_peak_lines(cp: dict) -> list[str]:
    L = ["## 7. 景氣山頂風險提示（資訊提示，不是評級或買賣訊號）", ""]
    mo = momentum_lines(cp.get("revenue_momentum") or {})
    if not cp.get("available"):
        return L + [f"- 不提供：{cp.get('reason', '沒有資料')}", ""] + mo
    y = cp["roe_years"]
    yn = lambda b: "—" if b is None else ("是" if b else "否")  # noqa: E731
    L += ["| 項目 | 數值 | 全市場百分位 |", "|---|---|---|",
          f"| 近四季 ROE／前一年／前兩年（期末權益） | {_p(y[0])}／{_p(y[1])}／{_p(y[2])} | — |",
          f"| ROE 高峰差（近四季 − 前兩年平均） | {_p(cp['roe_peak_gap'])} | {_p(cp['roe_peak_gap_percentile'], 0)} |",
          f"| 本益比（{cp.get('per_date') or '—'}） | {_n(cp['per'])} | {_p(cp['per_percentile'], 0)}（越低越便宜） |",
          f"| 營收年增（近四季） | {_p(cp['revenue_yoy'])} | {_p(cp['revenue_yoy_percentile'], 0)} |",
          f"| 落入「低本益比＋高營收年增」區（三分位） | {yn(cp['low_pe_high_growth_zone'])} | — |",
          f"| ROE 高峰差位於前 10% | {yn(cp['peak_gap_top_decile'])} | — |", ""]
    L += [f"- ⚠ {x}" for x in cp["flags"]] or ["- 目前沒有落入上述區間。"]
    L += ["", f"定義：{cp['definition']}（本益比百分位的樣本：{cp.get('universe', '—')} 檔本益比為正）"]
    L += [f"- {x}" for x in cp["context"]] + [""]
    return L + mo


def render(rep: dict) -> str:
    c, m = rep["company"], rep["metrics"]
    L = [f"# {rep['stock_id']} {c.get('stock_name') or ''} 研究資料報告（{rep['as_of']} 時點）", "",
         "> 只使用該日收盤時已可取得的資料。**不含評級分數、不含目標價**；不構成投資建議。", "",
         f"- 市場：{c.get('exchange')}｜產業：{c.get('industry_category')}"
         + (f"｜**已下市 {c['delisting_date']}**" if c.get("delisting_date") else ""),
         f"- 收盤價：{_n((rep['price'] or {}).get('close'))}（{(rep['price'] or {}).get('date', '—')}）",
         f"- 最新財報期：{m.get('latest_period') or '—'}｜指標完整度：{_p(m.get('completeness'), 0)}"]
    if rep["financial_sector"]:
        L.append("- **金融業**：財報科目與一般產業不同，毛利率、自由現金流等指標多為缺值，屬正常情況。")
    L += ["", "## 1. 目前的財務指標（近四季合計／期末餘額）", "",
          "| 指標 | 目前 | 近 12 季最低 | 中位數 | 最高 | 目前排名 |", "|---|---|---|---|---|---|"]
    names = {"gross_margin": "毛利率", "operating_margin": "營業利益率", "net_margin": "淨利率", "roe": "ROE",
             "cfo_to_net_income": "營業現金流 ÷ 淨利", "fcf_margin": "自由現金流率", "debt_ratio": "負債比",
             "receivables_growth_minus_revenue_growth": "應收帳款成長 − 營收成長",
             "inventory_growth_minus_revenue_growth": "存貨成長 − 營收成長"}
    for k, nm in names.items():
        h = rep["own_history"][k]
        fmt = _n if k == "cfo_to_net_income" else _p
        L.append(f"| {nm} | {fmt(h['current'])} | {fmt(h['min'])} | {fmt(h['median'])} | {fmt(h['max'])} | "
                 + ("—" if h["rank"] is None else f"由低到高第 {round(h['rank'] * h['n'])} / {h['n']}") + " |")
    other = [f"TTM 營收 {_bn(m.get('revenue_ttm'))} 億元（年增 {_p(m.get('revenue_yoy'))}）",
             f"TTM 母公司淨利 {_bn(m.get('net_income_parent_ttm'))} 億元"]
    if not rep["financial_sector"]:
        other += [f"TTM 營業現金流 {_bn(m.get('cfo_ttm'))} 億元", f"TTM 資本支出 {_bn(m.get('capex_ttm'))} 億元",
                  f"淨現金 {_bn(m.get('net_cash'))} 億元", f"流動比 {_n(m.get('current_ratio'))}",
                  f"速動比 {_n(m.get('quick_ratio'))}"]
    L += ["", "其他：" + "、".join(other) + "。", ""]
    L += ["### 需要留意的事實（只列正負號，不設門檻）", ""]
    L += [f"- {x}" for x in rep["facts"]] or ["- 無"]
    L += ["", "## 2. 財務趨勢（每季報告公布當時所知的近四季數字）", "",
          "| 財報期 | 可取得日 | 營收(億) | 年增 | 毛利率 | 營益率 | 淨利率 | ROE | 營業現金流÷淨利 | 自由現金流率 | 負債比 |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rep["trend"]:
        L.append(f"| {r['period_end']} | {r['known_from']} | {_bn(r['revenue_ttm'])} | {_p(r['revenue_yoy'])} | "
                 f"{_p(r['gross_margin'])} | {_p(r['operating_margin'])} | {_p(r['net_margin'])} | {_p(r['roe'])} | "
                 f"{_n(r['cfo_to_net_income'])} | {_p(r['fcf_margin'])} | {_p(r['debt_ratio'])} |")
    L += ["", "## 3. 月營收（近 24 個月）", "", "| 月份 | 營收(億) | 年增 | 累計年增 | 可取得日 | 依據 |", "|---|---|---|---|---|---|"]
    L += [f"| {r['month']} | {_bn(r['revenue'])} | {_p(r['yoy'])} | {_p(r['ytd_yoy'])} | {r['available_from']} | {BASIS.get(r['basis'], r['basis'])} |"
          for r in rep["monthly_revenue"]] or ["| — | — | — | — | — | — |"]
    L += ["", "## 4. 股利政策（依公告日）", "", "| 期別 | 公告日 | 現金股利 | 股票股利 | 除息日 |", "|---|---|---|---|---|"]
    L += [f"| {d['period_label']} | {d['announcement_date']} | {_n(d['cash_dividend'], 3)} | {_n(d['stock_dividend'], 3)} | "
          f"{d['cash_ex_date'] or '—'} |" for d in rep["dividends"]] or ["| — | — | — | — | — |"]
    v = rep["valuation"]
    L += ["", f"## 5. 估值倍數在自身歷史的位置（{v.get('history_from', '—')} ~ {v.get('date', '—')}）", "",
          "| 倍數 | 目前 | 歷史最低 | 中位數 | 最高 | 百分位 |", "|---|---|---|---|---|---|"]
    for k, nm in (("per", "本益比"), ("pbr", "股價淨值比"), ("dividend_yield", "殖利率(%)")):
        h = v.get(k) or {}
        L.append(f"| {nm} | {_n(h.get('current'))} | {_n(h.get('min'))} | {_n(h.get('median'))} | {_n(h.get('max'))} | "
                 + ("歷史不足 3 年" if h.get("percentile") is None else _p(h["percentile"], 0)) + " |")
    L += ["", "數值 ≤ 0 或缺值的日子（例如虧損期間的本益比）不列入歷史分布。", ""]
    mc, rd = rep["market_cap"], rep["reverse_dcf"]
    L += ["## 6. 反向 DCF：目前市值隱含多少成長", "",
          f"- 推估市值：股價淨值比 × 母公司權益 = {_bn(mc.get('by_pbr'))} 億元；本益比 × 近四季母公司淨利 = "
          f"{_bn(mc.get('by_per'))} 億元（差異 {_p(mc.get('relative_gap'))}）。"]
    if not rd.get("available"):
        L += [f"- 不計算：{rd.get('reason')}", ""]
    else:
        L += [f"- 模型：營收以固定年成長率成長 {rd['years']} 年，自由現金流率維持目前 TTM 的 {_p(rd['fcf_margin_ttm'])}，"
              "之後以永續成長率成長；加上淨現金。",
              "- **折現率與永續成長率是假設範圍，不是建議值**。表中數字是讓模型價值等於目前市值所需的年營收成長率。", "",
              "| 永續成長 \\ 折現率 | " + " | ".join(_p(r, 0) for r in rd["discount_rates"]) + " |",
              "|---|" + "---|" * len(rd["discount_rates"])]
        for tg in rd["terminal_growth"]:
            L.append(f"| {_p(tg, 0)} | " + " | ".join(_p(rd["implied_growth"].get(f"{tg}|{r}")) for r in rd["discount_rates"])
                     + " |")
        L += ["", "解讀方式：把隱含成長率和第 2、3 節的實際成長比較。隱含成長遠高於歷史，代表市場預期很高；"
              "遠低於歷史，代表市場預期保守。這不是買賣訊號。", ""]
    L += cycle_peak_lines(rep.get("cycle_peak") or {})
    L += ["## 8. 本報告不包含", ""] + [f"- {x}" for x in rep["not_included"]]
    return "\n".join(L) + "\n"
