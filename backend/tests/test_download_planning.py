"""Planning rules that keep weekly runs cheap: weekends cost no price requests; retries only for stocks
whose last request failed or was not usable yet."""

import pandas as pd

from backend.data.collectors.downloader import Downloader
from backend.database.db_manager import DatabaseManager

NOW = "2026-12-12T00:00:00+00:00"


class NoProvider:
    name = "none"


def _db(tmp_path):
    db = DatabaseManager(tmp_path / "plan.sqlite")
    db.initialize()
    days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2026-11-02", "2026-12-11")]      # Fri 12-11 last
    db.upsert("trading_calendar", [{"date": d, "exchange": "TWSE", "is_trading_day": 1, "session_type": "regular",
                                    "source": "test", "ingested_at": NOW} for d in days])
    db.upsert("security_master", [{"stock_id": s, "exchange": "TWSE", "security_type": "common", "source": "test",
                                   "updated_at": NOW} for s in ("2330", "2317", "3406")])
    return db


def test_weekend_after_covered_friday_plans_no_price_request(tmp_path):
    db = _db(tmp_path)
    db.log_download("TaiwanStockPrice", "2330", "2013-01-01", "2026-12-11", "success", row_count=1)
    db.log_download("TaiwanStockPER", "2330", "2013-01-01", "2026-12-11", "success", row_count=1)
    dl = Downloader(db, NoProvider(), as_of="2026-12-12", fundamentals_cfg={})        # Saturday evening
    # calendar never synced through Saturday: the weekend is unknown, keep asking (conservative)
    assert dl.plan("prices", "2330", "2013-01-01", "2026-12-12") == [("2026-12-04", "2026-12-12")]

    db.log_download("TaiwanStockTradingDate", "*", "2013-01-01", "2026-12-12", "success", row_count=1)
    dl = Downloader(db, NoProvider(), as_of="2026-12-12", fundamentals_cfg={})
    assert dl.last_trading_day("2026-12-12") == "2026-12-11"
    assert dl.plan("prices", "2330", "2013-01-01", "2026-12-12") == []
    assert dl.plan("per", "2330", "2013-01-01", "2026-12-12") == []
    assert dl.plan("revenue", "2330", "2013-01-01", "2026-12-12") != []   # not a daily dataset: unchanged
    db.close()


def test_pending_lists_stocks_whose_latest_request_failed_or_was_partial(tmp_path):
    db = _db(tmp_path)

    def log(sid, end, status, ts):
        db.upsert("data_download_log", [{"dataset": "TaiwanStockMonthRevenue", "stock_id": sid, "start_date": "2026-10-09",
                                         "end_date": end, "status": status, "row_count": 0, "attempts": 1,
                                         "updated_at": ts}], track_revisions=False)

    log("2330", "2026-12-10", "success", "2026-12-10T12:00:00+00:00")
    log("2317", "2026-12-10", "success", "2026-12-10T12:00:00+00:00")
    log("2317", "2026-12-12", "partial", "2026-12-12T18:00:00+00:00")    # newest: not usable yet
    log("3406", "2026-12-10", "success", "2026-12-10T12:00:00+00:00")
    log("3406", "2026-12-12", "failed", "2026-12-12T18:00:00+00:00")     # newest: network error
    dl = Downloader(db, NoProvider(), as_of="2026-12-18", fundamentals_cfg={})
    assert dl.pending("revenue", ["2330", "2317", "3406"]) == ["2317", "3406"]
    log("3406", "2026-12-18", "success", "2026-12-18T18:00:00+00:00")    # retried successfully
    assert dl.pending("revenue", ["2330", "2317", "3406"]) == ["2317"]
    db.close()
