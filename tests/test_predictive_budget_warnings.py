from datetime import date
from decimal import Decimal

from forecasting.backtest import Quantiles
from forecasting.budget_warnings import ApprovedBudget, ModelChoice, assess_budget
from forecasting.data import Dataset, Scope, day_range


def test_budget_warning_adds_only_remaining_costs_and_tracks_crossing():
    scope = Scope("azure-a", "engineering", "USD")
    history = {day: Decimal("4") for day in day_range(date(2026, 9, 1), 91)}
    december = {day: Decimal("5") for day in day_range(date(2026, 12, 1), 9)}
    dataset = Dataset({scope: history}, {"azure-a": "Azure A"}, 100, 9, [], {scope: december})
    budget = ApprovedBudget(scope, "Engineering monthly", Decimal("150"), date(2026, 12, 9))

    def predict(context):
        assert context.dates[-1] == date(2026, 12, 9)
        return (Quantiles(4, 6, 7),) * 30

    result = assess_budget(budget, ModelChoice("same weekday", 4.6), dataset, date(2026, 12, 10), 90, 365, predict)
    assert result["status"] == "projected_overrun"
    assert result["reported_spend"] == 45
    assert result["projected_spend"] == 177
    assert result["overrun"] == 27
    assert result["crossing_date"] == "2026-12-27"
    assert result["billing_provisional"] is True

    higher_budget = ApprovedBudget(scope, budget.name, Decimal("180"), budget.synced_on)
    near = assess_budget(higher_budget, ModelChoice("same weekday", 4.6), dataset, date(2026, 12, 10), 90, 365, predict)
    assert near["status"] == "projected_near_budget"
    assert near["overrun"] == 0
    assert near["crossing_date"] is None

    del december[date(2026, 12, 3)]
    missing = assess_budget(budget, ModelChoice("same weekday", 4.6), dataset, date(2026, 12, 10), 90, 365, predict)
    assert missing["status"] == "insufficient_data"
    assert missing["projected_spend"] is None
