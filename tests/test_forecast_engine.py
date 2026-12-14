from datetime import date, timedelta
from decimal import Decimal

from backend.logic import _forecast_variable


def test_weekday_baseline_recurses_through_full_month_without_future_leakage():
    first = date(2026, 1, 1)
    as_of = first + timedelta(days=35)
    history = {
        first + timedelta(days=index): Decimal(10 if (first + timedelta(days=index)).weekday() >= 5 else 100)
        for index in range(35)
    }
    history[as_of] = Decimal(10000)  # An incomplete current day is not training data.
    future = [as_of + timedelta(days=index) for index in range(1, 29)]
    predicted, validation = _forecast_variable(history, as_of, future)
    assert validation["model"] == "same weekday"
    assert validation["training_end"] == (as_of - timedelta(days=1)).isoformat()
    assert validation["backtest_samples"] >= 14
    assert validation["backtest_mae"] == 0
    assert predicted[-1] == (10 if future[-1].weekday() >= 5 else 100)
    assert all(amount <= 100 for amount in predicted)


def test_short_history_has_no_false_interval():
    as_of = date(2026, 12, 3)
    history = {as_of - timedelta(days=2): Decimal(30), as_of - timedelta(days=1): Decimal(40)}
    _, validation = _forecast_variable(history, as_of, [as_of + timedelta(days=1)])
    assert validation["backtest_samples"] == 0
    assert validation["interval_coverage"] is None
