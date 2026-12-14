import csv
from datetime import date, timedelta
from decimal import Decimal

import pytest

from forecasting.accuracy import by_scope_report, evaluation_dataset
from forecasting.backtest import Quantiles, compare, score_forecasts, select_folds
from forecasting.budget_replay import replay_budgets
from forecasting.data import Dataset, Scope, day_range, load_dataset


def make_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    return path


def test_cost_series_keeps_subscriptions_separate_and_does_not_fill_missing_days(tmp_path):
    base = {
        "usage_date": "2026-11-01", "subscription_id": "subscription-a", "subscription_name": "Azure A",
        "resource_group": "Development", "resource_id": "resource-a", "service_name": "App Service",
        "currency": "USD", "actual_cost_pretax": "3.50", "billing_status": "historical",
    }
    cost_path = tmp_path / "costs.csv"
    costs = [
        base,
        {**base, "service_name": "Storage", "actual_cost_pretax": "-0.75"},
        {**base, "usage_date": "2026-11-03", "actual_cost_pretax": "0.00"},
        {**base, "subscription_id": "subscription-b", "subscription_name": "Azure B"},
        {**base, "usage_date": "2026-12-01", "billing_status": "open_month_provisional"},
    ]
    coverage_path = make_csv(tmp_path / "coverage.csv", [
        {"subscription_id": "subscription-a", "window_start": "2026-11-01", "window_end": "2026-12-01",
         "status": "rows_returned", "row_count": 4},
        {"subscription_id": "subscription-b", "window_start": "2026-11-01", "window_end": "2026-12-01",
         "status": "rows_returned", "row_count": 1},
        {"subscription_id": "subscription-c", "window_start": "2026-11-01", "window_end": "2026-12-01",
         "status": "access_denied", "row_count": 0},
    ])
    dataset = load_dataset(make_csv(cost_path, costs), coverage_path)
    assert dataset.provisional_rows == 1
    assert dataset.series == {
        Scope("subscription-a", "development", "USD"): {
            date(2026, 11, 1): Decimal("2.75"), date(2026, 11, 3): Decimal("0.00"),
        },
        Scope("subscription-b", "development", "USD"): {date(2026, 11, 1): Decimal("3.50")},
    }
    with pytest.raises(ValueError, match="Duplicate billing aggregate"):
        load_dataset(make_csv(cost_path, costs + [base]), coverage_path)
    with pytest.raises(ValueError, match="Coverage count differs"):
        load_dataset(make_csv(cost_path, costs[1:]), coverage_path)


def test_model_choice_is_frozen_before_final_holdout():
    dates = day_range(date(2026, 1, 1), 180)
    scope = Scope("subscription-a", "production", "USD")
    amounts = {day: Decimal(5 if index < 150 else 20) for index, day in enumerate(dates)}
    dataset = Dataset({scope: amounts}, {scope.subscription_id: "Azure A"}, len(dates), 0, [])
    eligible, _ = select_folds(dataset, dates[-1], 3, 90, 365)

    def method(center):
        def forecast(context):
            assert not hasattr(context, "actual")
            assert context.dates[-1] <= dates[-1] - timedelta(days=30)
            assert len(context.dates) == len(context.costs)
            return (Quantiles(center - 1, center, center + 1),) * 30
        return forecast

    results = score_forecasts(eligible, [scope], {"history-winner": method(5), "future-winner": method(20)})
    comparisons, selected = compare(results)
    selection = next(row for row in selected if row["horizon_days"] == 30)
    assert selection["selected_method"] == "history-winner"
    assert selection["holdout_wape_pct"] == 75
    assert selection["passes_30_day_wape_target"] is False
    assert next(row for row in comparisons if row["phase"] == "holdout"
                and row["method"] == "future-winner" and row["horizon_days"] == 30)["wape_pct"] == 0

    del amounts[dates[-2]]
    eligible, quality = select_folds(dataset, dates[-1], 3, 90, 365)
    assert eligible == {}
    assert quality[0]["eligible_folds"] == 2


def test_accuracy_replaces_overlapping_costs_and_rolls_up_unallocated_by_currency():
    first, overlap, gap, current = day_range(date(2026, 11, 27), 4)
    usd = Scope("subscription", "platform", "USD")
    unallocated = Scope("subscription", "", "USD")
    eur = Scope("subscription", "platform", "EUR")
    history = Dataset({usd: {first: Decimal(5), overlap: Decimal(9)}, eur: {overlap: Decimal(3)}},
                      {"subscription": "Azure"}, 3, 0, [])
    combined = evaluation_dataset(history, {
        unallocated: {overlap: Decimal(-2)}, usd: {current: Decimal(20)},
    }, {}, current)
    assert combined.series[usd] == {first: Decimal(5), overlap: Decimal(0)}
    assert combined.series[Scope("subscription", "", "USD", subscription_total=True)] == {
        first: Decimal(5), overlap: Decimal(-2),
    }
    assert combined.series[Scope("subscription", "", "EUR", subscription_total=True)] == {overlap: Decimal(3)}
    assert all(gap not in costs and current not in costs for costs in combined.series.values())


def test_accuracy_fills_only_successfully_queried_days_within_reported_month():
    first, empty, failed, last = day_range(date(2026, 11, 15), 4)
    scope = Scope("subscription", "platform", "USD")
    dataset = evaluation_dataset(Dataset({}, {}, 0, 0, []), {scope: {first: Decimal(2), last: Decimal(3)}},
                                 {"subscription": "Azure"}, date(2026, 12, 1),
                                 covered={"subscription": {first, empty, last, date(2026, 10, 1)}})
    assert dataset.series[scope] == {first: Decimal(2), empty: Decimal(0), last: Decimal(3)}
    assert failed not in dataset.series[scope]


def test_accuracy_reports_monthly_totals_and_freezes_the_earlier_winner():
    days = day_range(date(2026, 1, 1), 180)
    scope = Scope("subscription", "platform", "USD")
    costs = {day: Decimal(5 if position < 150 else 20) for position, day in enumerate(days)}
    dataset = Dataset({scope: costs}, {"subscription": "Azure"}, len(costs), 0, [])
    selected, quality = select_folds(dataset, days[-1], 3, 90, 120)
    results = score_forecasts(selected, [scope], {
        "Chronos-2": lambda _: (Quantiles(None, 20, None),) * 30,
        "28-day mean": lambda _: (Quantiles(None, 5, None),) * 30,
    })
    scopes, segments = by_scope_report(dataset, results, quality)
    assert scopes[0]["validation_pick"] == "28-day mean"
    assert scopes[0]["windows"][-1]["phase"] == "holdout"
    assert scopes[0]["windows"][-1]["actual"] == 600
    assert segments[0]["holdout_wape"] == {"Chronos-2": 0, "28-day mean": 75}
    assert segments[0]["selection_wape"] == 75


def test_budget_replay_counts_early_missed_and_false_warnings():
    start = date(2026, 1, 1)
    dates = day_range(start - timedelta(days=90), 121)
    platform = Scope("subscription", "platform", "USD")
    dev = Scope("subscription", "development", "USD")
    dataset = Dataset({platform: dict.fromkeys(dates, Decimal(20)), dev: dict.fromkeys(dates, Decimal(2))},
                      {"subscription": "Azure"}, 242, 0, [])

    def warn(context, days):
        assert context.dates[-1] + timedelta(days=days) == dates[-1]
        return (Quantiles(None, 20, None),) * days

    replay = replay_budgets(dataset, {scope: (Decimal(200), "Azure budget") for scope in dataset.series}, dates[-1], {
        "Chronos-2": warn, "28-day mean": lambda _, days: (Quantiles(None, 0, None),) * days,
    }, 90, 120, 1)
    assert replay["methods"]["Chronos-2"] == {"evaluated": 2, "overruns": 1, "early": 1,
                                                   "late": 0, "missed": 0, "false_alerts": 1}
    assert replay["methods"]["28-day mean"]["missed"] == 1
    assert replay["methods"]["28-day mean"]["false_alerts"] == 0
