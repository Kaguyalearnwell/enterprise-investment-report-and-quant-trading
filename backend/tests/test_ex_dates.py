"""Ex-dates on typhoon closures. MOCK DATA modelled on 2024-07-24/25 (Typhoon Gaemi: market closed both days)."""
import pandas as pd

from backend.data.normalizers.ex_dates import effective_ex_dates
from backend.data.normalizers.price_limits import compute_limits
from backend.data.validators.checks import check_corporate_actions

DAYS = ["2024-07-22", "2024-07-23", "2024-07-26", "2024-07-29"]           # 24th and 25th closed


def actions(ex_date):
    return pd.DataFrame([{"stock_id": "9999", "ex_date": ex_date, "action_type": "cash_dividend", "before_price": 100.0,
                          "reference_price": 98.0, "limit_up": 107.8, "limit_down": 88.2, "adjustment_factor": 0.98}])


def test_closed_day_moves_to_next_trading_day_and_future_stays():
    a = effective_ex_dates(actions("2024-07-25"), DAYS)
    assert a.ex_date[0] == "2024-07-26" and a.ex_date_scheduled[0] == "2024-07-25"
    assert effective_ex_dates(actions("2024-07-23"), DAYS).ex_date[0] == "2024-07-23"      # normal day untouched
    assert effective_ex_dates(actions("2024-08-30"), DAYS).ex_date[0] == "2024-08-30"      # beyond the calendar


def test_moved_event_is_info_not_error():
    prices = pd.DataFrame([{"stock_id": "9999", "date": d, "close": 100.0, "has_price": 1} for d in DAYS])
    issues = check_corporate_actions(effective_ex_dates(actions("2024-07-24"), DAYS), prices, DAYS)
    assert "ex_date_not_trading_day" not in set(issues.category)
    moved = issues[issues.category == "ex_date_moved_market_closed"]
    assert len(moved) == 1 and moved.severity.iloc[0] == "info"
    raw_issues = check_corporate_actions(actions("2024-07-24"), prices, DAYS)                # without the mapping
    assert "ex_date_not_trading_day" in set(raw_issues.category)


def test_official_event_limits_apply_on_the_effective_day():
    raw = pd.DataFrame([{"stock_id": "9999", "date": d, "close": 100.0, "has_price": 1} for d in DAYS])
    lim = compute_limits(raw, effective_ex_dates(actions("2024-07-24"), DAYS), "2026-12-02T00:00:00+00:00")
    day = lim[lim.date == "2024-07-26"].iloc[0]
    assert day.basis == "official_event" and day.reference_price == 98.0
