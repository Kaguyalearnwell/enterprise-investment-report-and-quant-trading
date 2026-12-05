"""Cycle-peak risk hint. MOCK DATA: hand-written quarterly statements and P/E for a small market."""
import pandas as pd
import pytest

from backend.database.db_manager import DatabaseManager
from backend.research import cycle_peak
from backend.research.company_report import build, render

NOW = "2026-12-04T00:00:00+00:00"
AS_OF = "2024-04-01"


def _quarters(n_end="2023-12-31", n=12):
    return pd.period_range(end=pd.Period(n_end[:7], freq="M").asfreq("Q"), periods=n, freq="Q")


def _statements(sid, ni_by_year, rev_growth, eq=1000.0):
    """12 quarters (2021Q1-2023Q4): quarterly parent NI per year (oldest first); revenue grows by `rev_growth` in 2023."""
    rows = []
    for k, q in enumerate(_quarters()):
        pe = q.end_time.strftime("%Y-%m-%d")
        year = k // 4
        rev = 100.0 * (1 + rev_growth if year == 2 else 1.0)
        avail = f"{q.year + 1}-03-31" if q.quarter == 4 else f"{q.year}-{('05-15', '08-14', '11-14')[q.quarter - 1]}"
        for st, it, v in (("income", "Revenue", rev), ("income", "OperatingIncome", rev * 0.2),
                          ("income", "EquityAttributableToOwnersOfParent", ni_by_year[year]),
                          ("balance", "EquityAttributableToOwnersOfParent", eq)):
            rows.append({"stock_id": sid, "period_end": pe, "statement": st, "item": it, "value": v, "origin_name": it,
                         "available_from": avail, "availability_basis": "statutory_deadline", "source": "mock",
                         "ingested_at": NOW})
    return rows


@pytest.fixture
def db(tmp_path):
    cycle_peak._CACHE.clear()
    d = DatabaseManager(tmp_path / "c.sqlite")
    d.initialize()
    stocks = {  # id: (industry, quarterly NI per year, 2023 revenue growth, PER)
        "1001": ("航運業", (10, 10, 100), 1.0, 3.0),        # peak: ROE 10x, revenue doubled, P/E very low
        "1002": ("半導體業", (25, 25, 25), 0.05, 20.0),
        "1003": ("電子零組件業", (20, 22, 24), 0.10, 15.0),
        "1004": ("其他", (5, 5, 5), 0.00, 30.0),
        "1005": ("建材營造", (10, 12, 11), 0.02, 8.0),
        "1006": ("光電業", (30, 30, 10), -0.3, 50.0),
        "2801": ("金融保險業", (10, 10, 10), 0.0, 10.0),
    }
    d.upsert("security_master", [{"stock_id": s, "stock_name": f"MOCK{s}", "exchange": "TWSE", "industry_category": v[0],
                                  "security_type": "common", "source": "mock", "updated_at": NOW} for s, v in stocks.items()])
    rows = [r for s, v in stocks.items() for r in _statements(s, v[1], v[2])]
    # a 2024Q1 report published AFTER as_of must never be used
    rows += [{**r, "period_end": "2024-03-31", "available_from": "2024-05-15", "value": 1e9} for r in
             _statements("1002", (25, 25, 25), 0.05)[:4]]
    d.upsert("financial_statements", rows, track_revisions=False)
    d.upsert("valuation_daily", [{"stock_id": s, "date": "2024-03-29", "per": v[3], "pbr": 1.0, "dividend_yield": 0.0,
                                  "source": "mock", "ingested_at": NOW} for s, v in stocks.items()], track_revisions=False)
    yield d
    d.close()


def test_peak_gap_zone_and_flags(db):
    h = cycle_peak.hint(db, "1001", AS_OF)
    assert h["available"] and h["latest_period"] == "2023-12-31"
    assert h["roe_years"] == pytest.approx([0.4, 0.04, 0.04])           # 4 x 100 / 1000 vs 4 x 10 / 1000
    assert h["roe_peak_gap"] == pytest.approx(0.36)
    assert h["revenue_yoy"] == pytest.approx(1.0)
    assert h["low_pe_high_growth_zone"] is True and h["peak_gap_top_decile"] is True
    assert h["per_percentile"] == pytest.approx(1 / 6)                    # cheapest of 6 non-financial stocks
    assert len(h["flags"]) == 2 and all("評級" not in f for f in h["flags"])


def test_quiet_stock_and_financials_and_point_in_time(db):
    h = cycle_peak.hint(db, "1004", AS_OF)
    assert h["available"] and h["low_pe_high_growth_zone"] is False and h["peak_gap_top_decile"] is False
    assert h["flags"] == []
    assert cycle_peak.hint(db, "2801", AS_OF, financial=True)["available"] is False
    cs = cycle_peak.cross_section(db, AS_OF)
    assert "2801" not in cs.index                                         # financials are not in the cross-section
    assert cs.loc["1002", "latest_period"] == "2023-12-31"                # 2024Q1 not yet published on as_of
    assert cs.loc["1002", "roe_peak_gap"] == pytest.approx(0.0)


def test_report_carries_the_hint_and_never_a_rating(db):
    rep = build(db, "1001", AS_OF)
    assert rep["cycle_peak"]["low_pe_high_growth_zone"] is True
    text = render(rep)
    assert "景氣山頂風險提示" in text and "不是評級或買賣訊號" in text and "## 8. 本報告不包含" in text
    assert "score" not in rep and "target_price" not in rep


def _months(start: str, values: list[float]) -> list[tuple[str, float]]:
    p = pd.Period(start, freq="M")
    return [(str(p + k), v) for k, v in enumerate(values)]


def _revenue_rows(sid, months):
    """Monthly revenue published on the 10th of the next month."""
    return [{"stock_id": sid, "revenue_month": m, "revenue": v, "create_time": None,
             "available_from": (pd.Period(m, freq="M") + 1).strftime("%Y-%m-10"),
             "availability_basis": "fallback_rule", "source": "mock", "ingested_at": NOW} for m, v in months]


def test_revenue_momentum_facts_and_point_in_time(db):
    # 2023-03 .. 2024-03; peak 200 in 2023-12; 2024-03 (published 2024-04-10) is after as_of and must be ignored
    vals = [100, 100, 100, 100, 100, 100, 120, 150, 180, 200, 150, 100, 999]
    db.upsert("monthly_revenue", _revenue_rows("1001", _months("2023-03", vals)), track_revisions=False)
    mo = cycle_peak.hint(db, "1001", AS_OF)["revenue_momentum"]
    assert mo["available"] and mo["latest_month"] == "2024-02" and mo["latest_revenue"] == 100
    assert mo["momentum_3m"] == pytest.approx((200 + 150 + 100) / (120 + 150 + 180))
    assert mo["last3_months"] == ["2023-12", "2024-02"] and mo["prev3_months"] == ["2023-09", "2023-11"]
    assert mo["peak_month"] == "2023-12" and mo["months_since_peak"] == 2
    assert mo["drawdown_from_peak"] == pytest.approx(-0.5) and mo["months_in_window"] == 12
    assert "沒有統計或回測證據" in mo["note"] and "農曆年" in mo["note"]
    text = render(build(db, "1001", AS_OF))
    assert "月營收動能（現況事實描述）" in text and "-50.0%" in text and "期末權益" in text


def test_revenue_momentum_gap_and_missing(db):
    months = _months("2023-08", [100, 100, 100, 100, 100, 100, 100])
    del months[3]                                                       # 2023-11 missing
    db.upsert("monthly_revenue", _revenue_rows("1002", months), track_revisions=False)
    mo = cycle_peak.revenue_momentum(db, "1002", AS_OF)
    assert mo["available"] and mo["momentum_3m"] is None and "不連續" in mo["momentum_reason"]
    assert cycle_peak.revenue_momentum(db, "1003", AS_OF)["available"] is False
    # financials get no cycle-peak position, but still the monthly-revenue facts
    assert "revenue_momentum" in cycle_peak.hint(db, "2801", AS_OF, financial=True)


def test_universe_counts_positive_pe_only(db):
    db.upsert("valuation_daily", [{"stock_id": "1004", "date": "2024-03-29", "per": -5.0, "pbr": 1.0,
                                   "dividend_yield": 0.0, "source": "mock", "ingested_at": NOW}], track_revisions=False)
    cycle_peak._CACHE.clear()
    h = cycle_peak.hint(db, "1001", AS_OF)
    assert h["universe"] == 5 and h["per_percentile"] == pytest.approx(1 / 5)
    assert cycle_peak.hint(db, "1004", AS_OF)["low_pe_high_growth_zone"] is False
