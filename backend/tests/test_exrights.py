"""Corporate-action radar: official ex-rights lists, price-change discrepancies, FinMind resolution.

Fixtures are excerpts of REAL responses recorded 2026-12-08:
TWSE TWT49U and TPEx exDailyQ for 2026-11-01..2026-12-08, plus their "no data" answers.
The discrepancy case for 6277 uses the real TWSE values of its 2026-12-08 ex-dividend day
(previous close 69.70, close 68.10, 漲跌 printed as 'X0.00'). No network access.
"""
import json
from pathlib import Path

import pandas as pd
import pytest

from backend.core.retry import TransientError
from backend.data.collectors.exrights import ExRightsRadar, RadarResult, format_radar
from backend.data.collectors.snapshot import SnapshotUpdater
from backend.data.providers.official_exrights import (
    OfficialExRights,
    parse_tpex,
    parse_twse,
    roc_any,
)
from backend.database.db_manager import DatabaseManager, utc_now

FIX = Path(__file__).parent / "fixtures" / "official_exrights"
SNAP = Path(__file__).parent / "fixtures" / "official_openapi"


def body(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


class FakeLists:
    name = "official_exrights"

    def __init__(self):
        self.calls = []

    def fetch(self, exchange, start, end):
        self.calls.append((exchange, start, end))
        df = parse_twse(body("TWT49U_20261101_20261208.json")) if exchange == "TWSE" else \
            parse_tpex(body("exDailyQ_20261101_20261208.json"))
        return df[(df.ex_date >= start) & (df.ex_date <= end)]


@pytest.fixture
def db(tmp_path):
    d = DatabaseManager(tmp_path / "db.sqlite")
    d.initialize()
    now = utc_now()
    master = [(s, "TWSE", "common") for s in ("6165", "2345", "6277", "4912", "2414", "2330", "3037", "1101")] + \
             [(s, "TPEX", "common") for s in ("3289", "8390", "4749")] + [("00406A", "TWSE", "etf")]
    d.upsert("security_master", [{"stock_id": s, "stock_name": None, "exchange": e, "industry_category": None,
                                  "security_type": t, "delisting_date": None, "source": "test", "updated_at": now}
                                 for s, e, t in master])
    d.upsert("trading_calendar", [{"date": x, "exchange": "TWSE", "is_trading_day": 1, "session_type": "regular",
                                   "source": "test", "ingested_at": now}
                                  for x in ("2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08")])
    yield d
    d.close()


def price(sid, date, close):
    return {"stock_id": sid, "date": date, "open": close, "high": close, "low": close, "close": close, "volume": 1000,
            "turnover": close * 1000, "trade_count": 1, "has_price": 1, "source": "finmind", "ingested_at": utc_now()}


def action(sid, ex_date):
    return {"stock_id": sid, "ex_date": ex_date, "action_type": "cash_dividend", "cash_dividend": 1.0,
            "stock_dividend": None, "split_ratio": None, "capital_reduction_ratio": None, "before_price": 10.0,
            "reference_price": 9.0, "limit_up": None, "limit_down": None, "adjustment_factor": 0.9,
            "raw_payload": "{}", "source": "finmind", "ingested_at": utc_now()}


# ---- parsing ---------------------------------------------------------------------------------
def test_parse_official_lists():
    assert roc_any("115年11月02日") == "2026-11-02" and roc_any("115/12/04") == "2026-12-04"
    t = parse_twse(body("TWT49U_20261101_20261208.json")).set_index(["stock_id", "ex_date"])
    r = t.loc[("2345", "2026-12-04")]
    assert r.before_close == 1720.0 and r.reference_price == 1711.19 and r.kind == "權" and r.detector == "twse_twt49u"
    assert t.loc[("6277", "2026-12-08")].value == 2.3
    p = parse_tpex(body("exDailyQ_20261101_20261208.json")).set_index("stock_id")
    assert p.loc["3289"].kind == "息" and p.loc["8390"].kind == "權" and p.loc["4749"].reference_price == 697.5
    assert parse_twse(body("TWT49U_empty.json")).empty and parse_tpex(body("exDailyQ_empty.json")).empty


class FakeResponse:
    def __init__(self, payload, status=200):
        self.text = payload if isinstance(payload, str) else json.dumps(payload)
        self.status_code = status

    def json(self):
        return json.loads(self.text)          # the HTML security page raises a ValueError, like requests


class FakeSession:
    def __init__(self, responses):
        self.headers, self.calls, self.responses = {}, [], list(responses)

    def get(self, url, params, timeout):
        self.calls.append((url, dict(params)))
        return self.responses.pop(0)


def test_fetch_splits_long_ranges_and_retries_html_block():
    empty = body("TWT49U_empty.json")
    s = FakeSession([FakeResponse("<html>security</html>"), FakeResponse("", 307), FakeResponse(empty),
                     FakeResponse(empty), FakeResponse(empty)])
    df = OfficialExRights(session=s, min_interval=0, sleep=lambda x: None).fetch("TWSE", "2026-10-01", "2026-12-08")
    assert df.empty
    params = [p for _, p in s.calls]
    assert [(p["startDate"], p["endDate"]) for p in params] == [
        ("20261001", "20261031"), ("20261001", "20261031"), ("20261001", "20261031"), ("20261101", "20261201"),
        ("20261202", "20261208")]
    t = FakeSession([FakeResponse(body("exDailyQ_empty.json"))])
    OfficialExRights(session=t, min_interval=0, sleep=lambda x: None).fetch("TPEX", "2026-12-01", "2026-12-08")
    assert t.calls[0][1]["startDate"] == "2026/12/01"
    with pytest.raises(TransientError):
        bad = FakeSession([FakeResponse("<html/>")] * 4)
        OfficialExRights(session=bad, min_interval=0, sleep=lambda x: None).fetch("TWSE", "2026-12-01", "2026-12-08")


# ---- scan --------------------------------------------------------------------------------------
def test_scan_keeps_common_stocks_and_resumes_with_overlap(db):
    api = FakeLists()
    radar = ExRightsRadar(db, api, as_of="2026-12-08")
    res = RadarResult()
    radar.scan(res)
    assert api.calls == [("TWSE", "2026-10-09", "2026-12-08"), ("TPEX", "2026-10-09", "2026-12-08")]  # first: 60 days
    ev = db.read_sql("SELECT stock_id, ex_date, detector, status FROM corporate_action_events ORDER BY 2, 1")
    assert set(ev.stock_id) == {"6165", "2414", "2345", "4912", "6277", "3289", "8390", "4749"}    # no ETFs
    assert set(ev.status) == {"pending"} and res.new_events == 8 == res.listed
    db.conn.execute("UPDATE corporate_action_events SET status='resolved' WHERE stock_id='6165'")
    res2 = RadarResult()
    ExRightsRadar(db, api, as_of="2026-12-09").scan(res2)
    assert api.calls[-1] == ("TPEX", "2026-12-05", "2026-12-09")                     # last end - 3 days
    assert res2.new_events == 0
    assert db.read_sql("SELECT status FROM corporate_action_events WHERE stock_id='6165'").status[0] == "resolved"


def test_scan_dry_run_writes_nothing(db):
    res = RadarResult()
    ExRightsRadar(db, FakeLists(), as_of="2026-12-08").scan(res, dry_run=True)
    assert res.new_events == 8
    assert db.read_sql("SELECT COUNT(*) n FROM corporate_action_events").n[0] == 0
    assert db.read_sql("SELECT COUNT(*) n FROM data_download_log").n[0] == 0


# ---- price-change discrepancy -----------------------------------------------------------------
def test_discrepancy_flags_ex_dates_not_normal_days(db):
    db.upsert("daily_prices_raw", [price("6277", "2026-12-07", 69.70), price("3037", "2026-12-07", 710.0),
                                   price("2330", "2026-12-07", 2260.0), price("00406A", "2026-12-07", 8.0),
                                   price("1101", "2026-12-04", 24.0)])
    changes = pd.DataFrame([
        {"stock_id": "6277", "close": 68.10, "change": None, "change_text": "X0.00"},   # real TWSE ex-dividend day
        {"stock_id": "3037", "close": 677.0, "change": -33.0, "change_text": "-33.0000"},  # normal day: gap 0
        {"stock_id": "2330", "close": 2200.0, "change": 20.0, "change_text": "+20.00"},  # change vs reference: gap -80
        {"stock_id": "00406A", "close": 7.0, "change": 0.0, "change_text": "0.00"},      # ETF: ignored
        {"stock_id": "1101", "close": 25.0, "change": 0.1, "change_text": "0.10"},       # no row on prev day: skipped
        {"stock_id": "2345", "close": None, "change": None, "change_text": "---"},       # no trade: skipped
    ])
    flagged = ExRightsRadar(db, FakeLists(), as_of="2026-12-08").record_discrepancies("TWSE", "2026-12-08", changes)
    assert sorted(flagged) == ["2330", "6277"]
    ev = db.read_sql("SELECT stock_id, value, detail FROM corporate_action_events ORDER BY 1").set_index("stock_id")
    assert ev.loc["2330"].value == -80.0 and "X0.00" in ev.loc["6277"].detail


def test_snapshot_records_discrepancies(db):
    with_prev = [price("3037", "2026-12-04", 788.0), price("2330", "2026-12-04", 2260.0),
                 price("1101", "2026-12-04", 25.0)]           # 1101: 25.00 - 0.35 != 24.35 -> flagged
    db.upsert("daily_prices_raw", with_prev)

    class Snap:
        name = "official_openapi"

        def fetch(self, exchange, kind):
            return json.loads((SNAP / "STOCK_DAY_ALL.json").read_text(encoding="utf-8")), 200
    r = SnapshotUpdater(db, Snap(), as_of="2026-12-08").update("TWSE", "prices")
    assert r.flagged == ["1101"]
    assert db.read_sql("SELECT detector FROM corporate_action_events WHERE stock_id='1101'").detector[0] == \
        "price_discrepancy"


# ---- resolve through FinMind ------------------------------------------------------------------
def test_resolve_fetches_only_flagged_stocks_and_reprocesses(db):
    radar = ExRightsRadar(db, FakeLists(), as_of="2026-12-08")
    radar.scan(RadarResult())
    db.upsert("corporate_actions", [action("6165", "2026-11-02")])            # already downloaded earlier
    db.upsert("daily_prices_raw", [price("2330", "2026-12-04", 2260.0)])
    radar.record_discrepancies("TWSE", "2026-12-07",
                               pd.DataFrame([{"stock_id": "2330", "close": 2140.0, "change": 0.0, "change_text": "X0.00"}]))
    calls, processed = [], []

    def fetch(sid, start, end, with_cr):
        calls.append((sid, start, end, with_cr))
        if sid not in ("4912", "2330"):                     # FinMind has not published 4912 yet; 2330 is unexplained
            db.upsert("corporate_actions", [action(sid, e) for e in
                                            db.read_sql("SELECT ex_date FROM corporate_action_events WHERE stock_id=?",
                                                        (sid,)).ex_date])

    res = RadarResult()
    radar.resolve(res, fetch, process=lambda ids: processed.extend(ids))
    fetched = {c[0] for c in calls}
    assert "6165" not in fetched                                           # already present: no request
    assert fetched == {"2414", "2345", "4912", "6277", "3289", "8390", "4749", "2330"}
    assert ("2345", "2026-11-27", "2026-12-08", False) in calls             # window starts 7 days before ex date
    assert next(c for c in calls if c[0] == "2330")[3] is True              # discrepancy: also capital reductions
    assert len(res.resolved) == 7 and processed == sorted(set(processed)) and "4912" not in processed
    st = db.read_sql("SELECT stock_id, status, attempts FROM corporate_action_events").set_index("stock_id")
    assert st.loc["4912"].status == "pending" and st.loc["4912"].attempts == 1
    for _ in range(4):                                                      # FinMind never publishes it
        radar.resolve(RadarResult(), fetch)
    st = db.read_sql("SELECT stock_id, status, attempts FROM corporate_action_events").set_index("stock_id")
    assert st.loc["4912"].status == "unresolved" and st.loc["2330"].status == "unresolved"
    assert "unresolved" in format_radar(res)


def test_resolve_failure_does_not_burn_attempts(db):
    radar = ExRightsRadar(db, FakeLists(), as_of="2026-12-08")
    radar.scan(RadarResult())

    def fetch(sid, start, end, with_cr):
        raise RuntimeError("quota")
    res = RadarResult()
    radar.resolve(res, fetch)
    assert len(res.errors) == 8
    assert set(db.read_sql("SELECT attempts FROM corporate_action_events").attempts) == {0}


def test_dry_run_previews_pending_and_requests(db):
    db.upsert("corporate_actions", [action("6165", "2026-11-02")])
    res = RadarResult()
    radar = ExRightsRadar(db, FakeLists(), as_of="2026-12-08")
    radar.scan(res, dry_run=True)
    radar.resolve(res, lambda *a: pytest.fail("dry run must not fetch"), dry_run=True)
    assert len(res.pending) == 8 and "6165 2026-11-02 twse_twt49u" in res.pending
    assert "6165" not in res.would_fetch and len(res.would_fetch) == 7
    assert "would request FinMind for 7 stocks" in format_radar(res, dry_run=True)


def test_future_events_wait(db):
    res = RadarResult()
    radar = ExRightsRadar(db, FakeLists(), as_of="2026-12-04")
    radar.scan(res)
    radar.resolve(res, lambda *a: None, dry_run=True)
    assert all(p.split()[1] <= "2026-12-04" for p in res.pending) and not any("6277" in p for p in res.pending)
