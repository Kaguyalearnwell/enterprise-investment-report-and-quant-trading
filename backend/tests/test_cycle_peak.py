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
