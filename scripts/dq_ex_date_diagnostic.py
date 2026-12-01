"""Which ex-dates fail the 'ex_date_not_trading_day' check, and why (read-only).

    python scripts/dq_ex_date_diagnostic.py
"""
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.config.settings import get_settings  # noqa: E402
from backend.database.db_manager import DatabaseManager  # noqa: E402

db = DatabaseManager(get_settings().db_path)
cal = db.read_sql("SELECT date, is_trading_day FROM trading_calendar")
td = set(cal[cal.is_trading_day == 1].date)
a = db.read_sql("SELECT stock_id, ex_date, action_type, source FROM corporate_actions")
bad = a[~a.ex_date.isin(td)].copy()
bad["weekday"] = pd.to_datetime(bad.ex_date).dt.day_name()
bad["after_calendar_end"] = bad.ex_date > max(td)
print(f"calendar trading days {min(td)} ~ {max(td)}; corporate actions {len(a)}; not on a trading day {len(bad)} "
      f"({bad.stock_id.nunique()} stocks)")
g = bad.groupby(["ex_date", "weekday", "after_calendar_end"]).agg(n=("stock_id", "size"),
                                                                    types=("action_type", lambda s: ",".join(sorted(set(s)))),
                                                                    sources=("source", lambda s: ",".join(sorted(set(s)))))
pd.set_option("display.width", 200)
print(g.sort_values("n", ascending=False).head(40).to_string())
