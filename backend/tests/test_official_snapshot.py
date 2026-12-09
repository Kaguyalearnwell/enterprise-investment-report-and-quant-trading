"""Official OpenAPI daily snapshot: normalisation, filters, no-overwrite, coverage logging.

Fixtures are excerpts of REAL responses recorded 2026-12-08 (TWSE for 2026-12-07,
TPEx for 2026-12-08). No network access in these tests.
"""
import json
from pathlib import Path

import pytest

from backend.data.collectors.downloader import Downloader
from backend.data.collectors.snapshot import SnapshotUpdater, format_results
from backend.data.providers.official_openapi import (
    SnapshotError,
    normalize_prices,
    normalize_valuation,
    num,
    roc_date,
)
from backend.database.db_manager import DatabaseManager, utc_now

FIX = Path(__file__).parent / "fixtures" / "official_openapi"
FILES = {("TWSE", "prices"): "STOCK_DAY_ALL.json", ("TWSE", "per"): "BWIBBU_ALL.json",
         ("TPEX", "prices"): "tpex_mainboard_quotes.json", ("TPEX", "per"): "tpex_mainboard_peratio_analysis.json"}


def rows(exchange, kind):
    return json.loads((FIX / FILES[(exchange, kind)]).read_text(encoding="utf-8"))


class FakeAPI:
    name = "official_openapi"

    def __init__(self):
        self.calls = []

    def fetch(self, exchange, kind):
        self.calls.append((exchange, kind))
        return rows(exchange, kind), 200


@pytest.fixture
def db(tmp_path):
    d = DatabaseManager(tmp_path / "db.sqlite")
    d.initialize()
    now = utc_now()
    master = [("2330", "TWSE", "common"), ("3037", "TWSE", "common"), ("1101", "TWSE", "common"),
              ("1213", "TWSE", "common"), ("00400A", "TWSE", "etf"), ("6488", "TPEX", "common"),
              ("2073", "TPEX", "common"), ("1569", "TPEX", "common")]
    d.upsert("security_master", [{"stock_id": s, "stock_name": None, "exchange": e, "industry_category": None,
                                  "security_type": t, "delisting_date": None, "source": "test", "updated_at": now}
                                 for s, e, t in master])
    cal = ["2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08"]
    d.upsert("trading_calendar", [{"date": x, "exchange": "TWSE", "is_trading_day": 1, "session_type": "regular",
                                   "source": "test", "ingested_at": now} for x in cal])
    yield d
    d.close()


def test_parsers():
    assert roc_date("1151207") == "2026-12-07"
    assert roc_date("991231") == "2010-12-31"
    with pytest.raises(SnapshotError):
        roc_date("2026-12-07")
    assert num("1,234.50") == 1234.5 and num("----") is None and num("N/A") is None and num("") is None
    assert num("+8.00") == 8.0


def test_normalize_prices_units_and_no_price():
    df = normalize_prices(rows("TWSE", "prices"), "TWSE").set_index("stock_id")
    r = df.loc["3037"]
    assert r.date == "2026-12-07" and r.close == 710.0 and r.high == 745.0
    assert r.volume == 13915727 and r.turnover == 9946769660.0 and r.trade_count == 37726   # shares, NT$, trades
    assert r.has_price == 1 and r.source == "twse_openapi"
    nop = df.loc["00689R"]                       # traded 8 shares, but no published prices
    assert nop.has_price == 0 and nop.close is None and nop.volume == 8
    t = normalize_prices(rows("TPEX", "prices"), "TPEX").set_index("stock_id")
    assert t.loc["6488"].close == 541.0 and t.loc["6488"].date == "2026-12-08"
    assert t.loc["2073"].has_price == 0 and t.loc["2073"].open is None      # "----"


def test_normalize_valuation_missing_pe_is_null():
    v = normalize_valuation(rows("TWSE", "per"), "TWSE").set_index("stock_id")
    assert v.loc["3037"].per == 36.75 and v.loc["3037"].pbr == 6.56
    assert v.loc["1213"].per is None and v.loc["1213"].pbr == 0.68
    t = normalize_valuation(rows("TPEX", "per"), "TPEX").set_index("stock_id")
    assert t.loc["1569"].per is None and t.loc["6488"].dividend_yield == 1.42


def test_mixed_dates_rejected():
    r = rows("TWSE", "prices")
    r[0] = {**r[0], "Date": "1151204"}
    with pytest.raises(SnapshotError):
        normalize_prices(r, "TWSE")


def test_writes_common_stocks_only_and_archives(db, tmp_path):
    up = SnapshotUpdater(db, FakeAPI(), raw_dir=tmp_path / "raw", as_of="2026-12-08")
    res = {(r.exchange, r.kind): r for r in up.run()}
    p = res[("TWSE", "prices")]
    assert p.status == "ok" and p.date == "2026-12-07"
    assert p.common_matched == 3 and p.inserted == 3          # 2330 3037 1101; ETF skipped, 00689R unknown
    assert p.other_types == 1 and p.not_in_master == 1 and p.unknown_codes == ["00689R"]
    got = db.read_sql("SELECT stock_id, close, source FROM daily_prices_raw ORDER BY stock_id")
    assert got.stock_id.tolist() == ["1101", "2073", "2330", "3037", "6488"]
    assert set(got.source) == {"twse_openapi", "tpex_openapi"}
    span = db.read_sql("SELECT first_price_date, last_price_date FROM security_master WHERE stock_id='3037'")
    assert span.iloc[0].tolist() == ["2026-12-07", "2026-12-07"]
    assert db.read_sql("SELECT COUNT(*) n FROM valuation_daily").n[0] == 6
    assert (tmp_path / "raw" / "official_openapi" / "TWSE_prices" / "2026-12-07.json.gz").exists()
    assert "inserted=3" in format_results(list(res.values()))


def test_too_early_and_not_trading_day(db):
    r = SnapshotUpdater(db, FakeAPI(), as_of="2026-12-07").update("TPEX", "prices")
    assert r.status == "too_early" and r.inserted == 0      # TPEx snapshot is 12-08, before 18:00 -> provisional
    db.conn.execute("DELETE FROM trading_calendar WHERE date='2026-12-07'")
    db.conn.commit()
    r = SnapshotUpdater(db, FakeAPI(), as_of="2026-12-08").update("TWSE", "prices")
    assert r.status == "not_trading_day"
    assert db.read_sql("SELECT COUNT(*) n FROM daily_prices_raw").n[0] == 0


def test_existing_finmind_rows_are_compared_not_overwritten(db):
    now = utc_now()
    db.upsert("daily_prices_raw", [
        {"stock_id": "2330", "date": "2026-12-07", "open": 2215.0, "high": 2235.0, "low": 2140.0, "close": 2140.0,
         "volume": 34631897, "turnover": 75308842550.0, "trade_count": 243917, "has_price": 1, "source": "finmind",
         "ingested_at": now},
        {"stock_id": "3037", "date": "2026-12-07", "open": 731.0, "high": 745.0, "low": 710.0, "close": 711.0,
         "volume": 13915727, "turnover": 9946769660.0, "trade_count": 37726, "has_price": 1, "source": "finmind",
         "ingested_at": now}])
    up = SnapshotUpdater(db, FakeAPI(), as_of="2026-12-08")
    dry = up.update("TWSE", "prices", dry_run=True)
    assert dry.status == "dry_run" and dry.compared == 2 and dry.kept_existing == 2
    assert len(dry.mismatches) == 1 and dry.mismatches[0].startswith("3037: close 710.0 vs 711.0")
    assert db.read_sql("SELECT COUNT(*) n FROM daily_prices_raw").n[0] == 2     # dry run wrote nothing
    r = up.update("TWSE", "prices")
    assert r.inserted == 1 and r.kept_existing == 2                              # only 1101 new
    assert db.read_sql("SELECT close FROM daily_prices_raw WHERE stock_id='3037'").close[0] == 711.0
    assert db.read_sql("SELECT COUNT(*) n FROM data_revisions").n[0] == 0


def test_per_zero_and_null_count_as_same(db):
    """1213 has no P/E and no dividend: TWSE leaves both fields empty (NULL), FinMind writes 0."""
    db.upsert("valuation_daily", [{"stock_id": "1213", "date": "2026-12-07", "per": 0.0, "pbr": 0.68,
                                   "dividend_yield": 0.0, "source": "finmind", "ingested_at": utc_now()},
                                  {"stock_id": "3037", "date": "2026-12-07", "per": 36.75, "pbr": 6.60,
                                   "dividend_yield": 0.28, "source": "finmind", "ingested_at": utc_now()}])
    r = SnapshotUpdater(db, FakeAPI(), as_of="2026-12-08").update("TWSE", "per", dry_run=True)
    assert r.compared == 2 and r.mismatches == ["3037: pbr 6.56 vs 6.6 (db source finmind)"]


def test_coverage_logged_only_when_contiguous(db):
    """Stocks whose FinMind coverage reaches the previous trading day get the new day logged;
    a stock with a gap is NOT logged, so `download prices` still fetches the missing days."""
    db.log_download("TaiwanStockPrice", "2330", "2013-01-01", "2026-12-04", "success", row_count=100)  # contiguous
    db.log_download("TaiwanStockPrice", "3037", "2013-01-01", "2026-12-03", "success", row_count=100)  # 12-04 missing
    up = SnapshotUpdater(db, FakeAPI(), as_of="2026-12-08")
    r = up.update("TWSE", "prices")
    assert r.coverage_logged == 1 and r.gap_not_logged == 2          # 3037 gap, 1101 never downloaded
    logged = db.read_sql("SELECT stock_id, start_date, end_date FROM data_download_log "
                         "WHERE dataset='TaiwanStockPrice' AND start_date='2026-12-07'")
    assert logged.stock_id.tolist() == ["2330"]

    class NoProvider:
        name = "none"
    dl = Downloader(db, NoProvider(), as_of="2026-12-07", fundamentals_cfg={})
    assert dl.plan("prices", "2330", "2013-01-01", "2026-12-07") == []                              # nothing to fetch
    assert dl.plan("prices", "3037", "2013-01-01", "2026-12-07") == [("2026-11-26", "2026-12-07")]  # gap refetched


def _cut_calendar(db, last):
    db.conn.execute("DELETE FROM trading_calendar WHERE date > ?", (last,))
    db.conn.commit()


def test_calendar_behind_is_extended_when_contiguous(db):
    """`download reference` cuts the calendar at the day it ran. A snapshot for the next weekday
    is accepted (the exchange published quotes for it) and appended to the calendar."""
    _cut_calendar(db, "2026-12-04")                                    # Friday
    db.log_download("TaiwanStockPrice", "2330", "2013-01-01", "2026-12-04", "success", row_count=100)
    up = SnapshotUpdater(db, FakeAPI(), as_of="2026-12-08")
    dry = up.update("TWSE", "prices", dry_run=True)
    assert dry.status == "dry_run" and "would be added" in dry.calendar_note
    assert db.read_sql("SELECT COUNT(*) n FROM trading_calendar WHERE date='2026-12-07'").n[0] == 0
    r = up.update("TWSE", "prices")                                    # Monday 12-07
    assert r.status == "ok" and r.inserted == 3 and "added to trading_calendar" in r.calendar_note
    cal = db.read_sql("SELECT exchange, source FROM trading_calendar WHERE date='2026-12-07' ORDER BY 1")
    assert cal.exchange.tolist() == ["TPEX", "TWSE"] and set(cal.source) == {"twse_openapi"}
    assert r.coverage_logged == 1                                      # 2330: 12-04 -> 12-07 contiguous
    r2 = up.update("TPEX", "prices")                                   # Tuesday 12-08 follows 12-07
    assert r2.status == "ok" and "added to" in r2.calendar_note


def test_calendar_far_behind_accepts_but_does_not_extend(db):
    _cut_calendar(db, "2026-12-03")                                    # Thursday; 12-04 and 12-07 unknown
    db.log_download("TaiwanStockPrice", "6488", "2013-01-01", "2026-12-07", "success", row_count=100)
    db.log_download("TaiwanStockPrice", "2073", "2013-01-01", "2026-12-04", "success", row_count=100)
    r = SnapshotUpdater(db, FakeAPI(), as_of="2026-12-08").update("TPEX", "prices")
    assert r.status == "ok" and r.inserted == 2 and "not extended" in r.calendar_note
    assert db.read_sql("SELECT MAX(date) d FROM trading_calendar").d[0] == "2026-12-03"
    # previous weekday (12-07) is required: 6488 is contiguous, 2073 stops at 12-04 -> gap kept visible
    assert r.coverage_logged == 1 and r.gap_not_logged == 1


def test_weekend_after_calendar_refused(db):
    class SaturdayAPI(FakeAPI):
        def fetch(self, exchange, kind):
            return [{**x, "Date": "1151205"} for x in rows(exchange, kind)], 200
    _cut_calendar(db, "2026-12-04")
    r = SnapshotUpdater(db, SaturdayAPI(), as_of="2026-12-08").update("TWSE", "prices")
    assert r.status == "not_trading_day"
