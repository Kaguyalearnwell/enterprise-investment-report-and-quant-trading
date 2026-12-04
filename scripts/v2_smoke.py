"""v2-1 plumbing check on real data: legacy E entry dates pushed through the NEW execution layer.

    python scripts/v2_smoke.py [--stocks 2330 2317 ...]

This is NOT a research result. It only proves the v2 loader, universe, market tilt, sleeves,
minimum-position rules and costs work end to end. To stay clean of the Validation period
(already seen for the legacy strategy) and of the sealed OOS, it reports IN-SAMPLE ONLY.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.backtesting import performance as pf  # noqa: E402
from backend.config.settings import get_settings  # noqa: E402
from backend.config.strategy_config import load_config  # noqa: E402
from backend.database.db_manager import DatabaseManager  # noqa: E402
from backend.database.schema import ENTRY_BITS  # noqa: E402
from backend.v2.config import load_v2_config  # noqa: E402
from backend.v2.data import load  # noqa: E402
from backend.v2.engine import V2PortfolioEngine  # noqa: E402
from backend.v2.execution import cost_model  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stocks", nargs="*")
    args = ap.parse_args()
    db = DatabaseManager(get_settings().db_path)
    legacy, cfg = load_config(), load_v2_config()
    last = db.read_sql("SELECT MAX(date) d FROM daily_prices_raw").d[0]
    all_days = db.get_trading_days("2015-01-01", last, as_of=last)
    sp = legacy["split"]
    seg = pf.split_segments(all_days, (sp["in_sample"], sp["validation"], sp["out_of_sample"]), sp["embargo_bars"])
    start, end = seg["IS"]
    data = load(db, cfg, start, end, args.stocks)
    vid = db.read_sql("SELECT strategy_version_id FROM strategy_versions WHERE params LIKE '%include_today%' "
                      "ORDER BY created_at DESC LIMIT 1").iloc[0, 0]
    ph = ",".join("?" * len(data.bars))
    e = db.read_sql(f"SELECT stock_id, date FROM strategy_signals WHERE strategy_version_id=? AND (entries & ?) > 0 "
                    f"AND stock_id IN ({ph}) AND date BETWEEN ? AND ?", (vid, ENTRY_BITS["E"], *data.bars, start, end))
    signals, dropped = {}, 0
    for r in e.itertuples(index=False):
        el = data.eligible[r.stock_id].set_index("date")
        f = data.features[r.stock_id].set_index("date")
        if not bool(el.eligible.get(r.date, False)) or pd.isna(f.atr_raw.get(r.date)):
            dropped += 1                                   # outside the v2 pool (median turnover / price floor)
            continue
        signals.setdefault(r.date, []).append({"stock_id": r.stock_id, "sleeve": "satellite", "engine": "legacy_E_plumbing",
                                               "signal_date": r.date, "close": float(f.close[r.date]),
                                               "atr": float(f.atr_raw[r.date])})
    tilt = dict(zip(data.tilt.date, data.tilt.satellite_budget))
    res = V2PortfolioEngine(cfg, cost_model(cfg, "base")).run(data.days, data.bars, signals, data.actions, data.meta,
                                                               tilt, dict(zip(data.tilt.date, data.tilt.state)))
    daily, trades = pd.DataFrame(res.daily), pd.DataFrame(res.trades)
    m = {**pf.equity_metrics(daily), **(pf.trade_metrics(trades[trades.is_closed == 1], daily) if len(trades) else {})}
    print(f"stocks {len(data.bars)} (excluded {sum(len(v) for v in data.excluded.values())}); IS {start} ~ {end}")
    print(f"legacy E entries {len(e)}; outside the v2 pool {dropped}; passed to the engine {len(e) - dropped}")
    print("tilt days:", data.tilt.state.value_counts().to_dict())
    print("skipped:", dict(sorted(res.skipped.items(), key=lambda kv: -kv[1])[:8]))
    keys = ("trades", "cagr", "sharpe", "max_drawdown", "expectancy_r", "aggregate_r", "median_r", "total_costs")
    print("IS metrics (plumbing only):", {k: round(float(m[k]), 4) for k in keys if k in m and m[k] is not None})
    return 0


if __name__ == "__main__":
    sys.exit(main())
