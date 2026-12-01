"""Diagnose the R-multiple statistics of strategy E (In-Sample + Validation only; OOS is never simulated).

    python scripts/stage5_r_diagnostic.py

Why: on the full market, Stage 5 showed a positive average P&L per trade but a negative mean R
(R = trade P&L / initial risk). A mean of ratios is dominated by trades whose initial risk (shares x stop
distance) is tiny. This script lists those trades and reports R summaries that are not dominated by them.
It changes nothing in the database except reading; output: reports/stage5_r_diagnostic.md
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.config.settings import get_settings  # noqa: E402
from backend.config.strategy_config import load_config  # noqa: E402
from backend.data.collectors.downloader import default_as_of  # noqa: E402
from backend.database.db_manager import DatabaseManager  # noqa: E402
from backend.experiments.context import ExperimentContext  # noqa: E402
from backend.strategies.fib_bb_weekly import VERSIONS  # noqa: E402
from backend.strategies.runner import SignalRunner  # noqa: E402


def main() -> int:
    db = DatabaseManager(get_settings().db_path)
    cfg = load_config()
    vid = SignalRunner(db, cfg, default_as_of()).register_version("include_today")
    ctx = ExperimentContext(db, cfg, vid)
    trades, _ = ctx.simulate(ctx.signals_for(VERSIONS["E"]))
    t = trades[trades.is_closed == 1].copy()
    t["risk"] = t.shares * (t.entry_price - t.initial_stop)
    t["stop_pct"] = (t.entry_price - t.initial_stop) / t.entry_price
    t["risk_pct_of_invested"] = t.risk / t.invested
    t["R"] = t.r_multiple.astype(float)
    L = ["# Stage 5 診斷：期望值 R 與損益方向不一致（策略 E，IS＋Validation）", "",
         f"- 股票數 {len(ctx.ids)}；期間 {ctx.start} ~ {ctx.end}（OOS 未模擬）", ""]
    for seg in ("IS", "VALIDATION"):
        a, b = ctx.segments[seg]
        s = t[(t.entry_date >= a) & (t.entry_date <= b)]
        r = s.R.dropna()
        L += [f"## {seg}（{a} ~ {b}，{len(s)} 筆）", "",
              "| 指標 | 數值 |", "|---|---|",
              f"| 每筆平均損益（元） | {s.pnl.mean():,.0f} |",
              f"| 平均 R（Stage 5 使用） | {r.mean():.3f} |",
              f"| 中位數 R | {r.median():.3f} |",
              f"| 總損益 ÷ 總初始風險（彙總 R） | {s.pnl.sum() / s.risk.sum():.3f} |",
              f"| 去掉最極端 1%（兩端各 0.5%）的平均 R | {r[(r >= r.quantile(.005)) & (r <= r.quantile(.995))].mean():.3f} |",
              f"| R < −5 的筆數 | {(r < -5).sum()} |", f"| R > 10 的筆數 | {(r > 10).sum()} |",
              f"| 停損距離 < 1% 進場價的筆數 | {(s.stop_pct < 0.01).sum()} |",
              f"| 停損距離中位數（占進場價） | {s.stop_pct.median():.2%} |", ""]
    cols = ["stock_id", "stock_name", "signal_date", "entry_date", "exit_date", "exit_reason", "entry_price",
            "initial_stop", "stop_pct", "shares", "risk", "pnl", "R"]
    ext = t.reindex(t.R.abs().sort_values(ascending=False).index).head(25)[cols]
    L += ["## |R| 最大的 25 筆", "", "| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for row in ext.itertuples(index=False):
        L.append("| " + " | ".join(f"{v:.4f}" if isinstance(v, float) and abs(v) < 1 else
                                   (f"{v:,.2f}" if isinstance(v, float) else str(v)) for v in row) + " |")
    v = db.latest_verdicts()
    fail = v[v.verdict == "FAIL"]
    reasons = fail.reasons.fillna("").str.split(";").explode().str.strip().str.replace(r"×\d+$", "", regex=True)
    L += ["", f"## 資料品質 FAIL 而被排除的股票：{len(fail)} 檔", "", "| 原因 | 檔數 |", "|---|---|"]
    L += [f"| {k} | {n} |" for k, n in reasons[reasons != ""].value_counts().head(20).items()]
    out = ROOT / "reports" / "stage5_r_diagnostic.md"
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"written {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
