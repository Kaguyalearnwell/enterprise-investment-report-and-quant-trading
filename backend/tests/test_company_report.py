"""Company research data sheet on REAL 2330 statements (FinMind fixtures, recorded 2026-11-27).

The data sheet must be point in time, must never produce a rating or a target price, and the
reverse DCF must reproduce the market value it was solved for.
"""
import math

import pytest

from backend.research.company_report import build, render, reverse_dcf_grid
from backend.valuation.models import DCFInput, dcf

from .test_financial_metrics import NOW, db  # noqa: F401


def _price(d, day, close):
    d.upsert("daily_prices_raw", [{"stock_id": "2330", "date": day, "open": close, "high": close, "low": close,
                                   "close": close, "volume": 1.0, "turnover": close, "trade_count": 1, "has_price": 1,
                                   "source": "test", "ingested_at": NOW}])


def test_point_in_time_and_no_rating_or_target(db):  # noqa: F811
    _price(db, "2025-03-28", 950.0)
    rep = build(db, "2330", "2025-03-31")                     # the 2024 annual report is not public yet
    assert rep["metrics"]["latest_period"] == "2024-09-30"
    assert all(r["known_from"] <= "2025-03-31" for r in rep["trend"])
    assert rep["price"] == {"date": "2025-03-28", "close": 950.0}
    text = render(rep)
    assert "目標價" in text and "不含評級分數" in text           # stated as NOT included
    assert "score" not in rep and "target_price" not in rep
    assert build(db, "2330", "2025-04-01")["metrics"]["latest_period"] == "2024-12-31"


def test_missing_valuation_means_no_reverse_dcf(db):  # noqa: F811
    rep = build(db, "2330", "2025-04-01")                     # no PER/PBR rows loaded in this fixture
    assert rep["reverse_dcf"]["available"] is False


def test_reverse_dcf_grid_reproduces_the_market_value():
    m = {"revenue_ttm": 1000.0, "fcf_margin": 0.2, "net_cash": 100.0}
    grid = reverse_dcf_grid(5000.0, m)
    g = grid["implied_growth"]["0.02|0.1"]
    x = DCFInput(revenue0=1000.0, growth=[g] * 10, operating_margin=[0.2] * 10, tax_rate=0.0,
                 reinvestment_rate=[0.0] * 10, wacc=0.10, terminal_growth=0.02, net_cash=100.0, shares=1.0)
    assert dcf(x)["equity_value"] == pytest.approx(5000.0, rel=1e-6)
    # a higher discount rate needs more growth to justify the same value
    assert grid["implied_growth"]["0.02|0.12"] > g > grid["implied_growth"]["0.02|0.08"]
    assert reverse_dcf_grid(5000.0, {**m, "fcf_margin": -0.1})["available"] is False     # never on negative FCF
    assert reverse_dcf_grid(math.nan, m)["available"] is False
