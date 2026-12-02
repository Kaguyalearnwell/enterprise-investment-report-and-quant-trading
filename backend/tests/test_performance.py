"""Trade statistics. MOCK DATA: two hand-written trades."""
import pandas as pd
import pytest

from backend.backtesting.performance import trade_metrics


def test_aggregate_r_is_not_dominated_by_a_tiny_position():
    # a normal winner (risk 5,000, +6,000) and a 1-share position (risk 0.5, -40 of commission)
    t = pd.DataFrame([
        {"trade_id": 1, "pnl": 6000.0, "shares": 1000.0, "entry_price": 100.0, "initial_stop": 95.0,
         "r_multiple": 1.2, "return_pct": 0.06, "exit_date": "2021-01-10", "holding_days": 10, "costs": 300.0, "is_closed": 1},
        {"trade_id": 2, "pnl": -40.0, "shares": 1.0, "entry_price": 10.0, "initial_stop": 9.5,
         "r_multiple": -80.0, "return_pct": -4.0, "exit_date": "2021-01-12", "holding_days": 3, "costs": 40.0, "is_closed": 1},
    ])
    m = trade_metrics(t)
    assert m["expectancy_r"] == pytest.approx(-39.4)                        # mean of ratios: misleading
    assert m["aggregate_r"] == pytest.approx(5960.0 / 5000.5)               # sum P&L / sum risk: ~ +1.19R
    assert m["median_r"] == pytest.approx(-39.4)


def test_benchmark_metrics_buy_and_hold_index():
    from backend.backtesting.performance import benchmark_metrics
    idx = pd.DataFrame({"date": ["2021-01-04", "2021-01-05", "2021-01-06", "2021-01-07"],
                        "value": [100.0, 110.0, 99.0, 121.0]})
    m = benchmark_metrics(idx, "2021-01-05", "2021-01-07")
    assert m["total_return"] == pytest.approx(0.10)                       # 110 -> 121, the first day excluded
    assert m["max_drawdown"] == pytest.approx(0.10)                       # 110 -> 99
