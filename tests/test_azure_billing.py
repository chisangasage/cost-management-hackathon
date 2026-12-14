import csv
from datetime import date, timedelta
from decimal import Decimal

from forecasting.azure_backfill import backfill_subscription, missing_windows
from forecasting.azure_billing import BillingStore, DailyCost, normalize_billing, refresh_subscription
from forecasting.data import Scope, day_range
from forecasting.deployment_evaluation import update_deployment_evidence


SUBSCRIPTION = "10000000-0000-4000-8000-000000000009"
RESOURCE = f"/subscriptions/{SUBSCRIPTION}/resourcegroups/engineering/providers/microsoft.storage/storageaccounts/test"


def test_billing_normalization_retains_unallocated_costs_and_preserves_decimal_precision():
    start = date(2026, 12, 1)
    columns = [{"name": field} for field in ("PreTaxCost", "UsageDate", "ResourceGroupName", "ResourceId", "Currency")]
    pages = [{"properties": {"columns": columns, "rows": [
        ["0.000001", 20261201, "Engineering", RESOURCE.upper(), "USD"],
        ["0.000003", 20261201, "Engineering", RESOURCE, "USD"],
        ["2.99", 20261201, None, None, "EUR"],
        ["99", 20261202, "Engineering", RESOURCE, "USD"],
    ]}}]
    result = normalize_billing(SUBSCRIPTION, pages, start, start + timedelta(days=1))
    assert result == [DailyCost(start, "", "", "EUR", Decimal("2.99")),
                      DailyCost(start, "engineering", RESOURCE, "USD", Decimal("0.000004"))]


def test_cost_refresh_replaces_corrected_rows_and_keeps_cache_on_failure(tmp_path):
    store = BillingStore(tmp_path / "azure_billing.sqlite3")
    first = date(2026, 12, 1)
    second = first + timedelta(days=1)
    fourth = first + timedelta(days=3)
    fifth = first + timedelta(days=4)
    group = Scope(SUBSCRIPTION, "engineering", "USD")
    row = DailyCost(first, group.resource_group, RESOURCE, "USD", Decimal("1.05"))
    store.record(SUBSCRIPTION, "Azure Test", first, second, 1, "collected", [row])
    store.record(SUBSCRIPTION, "Azure Test", first, second, 2, "collected",
                 [DailyCost(first, group.resource_group, RESOURCE, "USD", Decimal("0.90"))])
    store.record(SUBSCRIPTION, "Azure Test", second, fourth, 3, "rate_limited", None)
    store.record(SUBSCRIPTION, "Azure Test", fourth, fifth, 4, "collected",
                 [DailyCost(fourth, group.resource_group, RESOURCE, "USD", Decimal("2"))])
    store.record(SUBSCRIPTION, "Azure Test", first, second, 1, "collected", [row])

    costs, resources = store.history(SUBSCRIPTION, first, fifth)
    assert costs[group] == resources[RESOURCE, "USD"] == {first: Decimal("0.90"), fourth: Decimal(2)}
    coverage = store.coverage([SUBSCRIPTION], first, fifth)[0]
    assert coverage["queried_days"] == 2
    assert coverage["totals"] == {"USD": "2.90"}
    with store.write_csv([SUBSCRIPTION], first, fifth).open(newline="", encoding="utf-8") as handle:
        exported = list(csv.DictReader(handle))
    assert len(exported) == 2
    assert {item["BillingStatus"] for item in exported} == {"reported"}


def test_deployment_shows_reported_progress_before_scoring_settled_costs():
    as_of = date(2026, 12, 11)
    window = day_range(as_of, 30)
    deployment = {"id": "change", "resource_id": RESOURCE, "scope_id": "group", "change_type": "Create",
                  "estimate": {"as_of": as_of.isoformat(), "end": window[-1].isoformat(), "baseline": None,
                               "quote": {"first_30_days": 6, "budget_comparison": None}}}
    state = {"deployments": {"change": deployment}}
    key = (RESOURCE, "USD")
    update_deployment_evidence(state, [], {}, resource_reported={key: {window[0]: Decimal("0.10"), window[1]: Decimal("0.15")}},
                               resource_settled={key: {day: Decimal("0.20") for day in window[:-1]}})
    assert deployment["evaluation"]["reported_days"] == 2
    assert deployment["evaluation"]["reported_cost"] == 0.25
    assert "resource_actual_30_days" not in deployment["evaluation"]

    update_deployment_evidence(state, [], {}, resource_settled={key: {day: Decimal("0.18") for day in window}})
    assert deployment["evaluation"]["resource_actual_30_days"] == 5.4
    assert deployment["evaluation"]["resource_error"] == 0.6


def test_daily_refresh_reuses_success_and_backfills_recent_billing_adjustments(tmp_path, monkeypatch):
    store = BillingStore(tmp_path / "azure_billing.sqlite3")
    first = date(2026, 12, 11)
    queries = []

    class Azure:
        def __init__(self, subscription, client):
            assert subscription == SUBSCRIPTION

        def fetch_billing_costs(self, start, end):
            queries.append((start, end))
            return []

    monkeypatch.setattr("forecasting.azure_billing.AzureCostConnector", Azure)
    refresh_subscription(store, SUBSCRIPTION, "Azure Test", first)
    refresh_subscription(store, SUBSCRIPTION, "Azure Test", first)
    refresh_subscription(store, SUBSCRIPTION, "Azure Test", first + timedelta(days=1))

    assert queries == [(first - timedelta(days=120), first), (first - timedelta(days=7), first + timedelta(days=1))]


def test_backfill_splits_calendar_months_and_skips_successful_empty_days():
    start, end = date(2026, 1, 29), date(2026, 2, 4)
    already_queried = {date(2026, 1, 30), date(2026, 2, 2)}
    assert list(missing_windows(start, end, already_queried)) == [
        (date(2026, 1, 29), date(2026, 1, 30)), (date(2026, 1, 31), date(2026, 2, 1)),
        (date(2026, 2, 1), date(2026, 2, 2)), (date(2026, 2, 3), end),
    ]


def test_backfill_keeps_existing_cost_grain_and_latest_refresh_status(tmp_path):
    store = BillingStore(tmp_path / "azure_billing.sqlite3")
    old, current, end = day_range(date(2026, 11, 28), 3)
    scope = Scope(SUBSCRIPTION, "engineering", "USD")
    store.record(SUBSCRIPTION, "Azure Test", current, end, 500, "collected",
                 [DailyCost(current, scope.resource_group, RESOURCE, "USD", Decimal(8))])
    store.record_historical(SUBSCRIPTION, "Azure Test", old, end, "group_only", [
        DailyCost(old, scope.resource_group, "", "USD", Decimal(5)),
        DailyCost(current, scope.resource_group, "", "USD", Decimal(15)),
    ])
    store.record_historical(SUBSCRIPTION, "Azure Test", old, end, "rate_limited", None)
    costs, names, covered = store.observed_group_costs(end)
    assert costs == {scope: {old: Decimal(5), current: Decimal(8)}}
    assert names[SUBSCRIPTION] == "Azure Test"
    assert covered == {SUBSCRIPTION: {old, current}}
    assert store.previous(SUBSCRIPTION)["to_day"] == end.isoformat()
    with store.connect() as conn:
        assert conn.execute("SELECT status FROM historical_queries").fetchone() == ("group_only",)


def test_group_backfill_retries_rejected_span_by_month_and_resumes(tmp_path, monkeypatch):
    store = BillingStore(tmp_path / "azure_billing.sqlite3")
    start, end = date(2026, 1, 1), date(2026, 4, 1)
    attempted = []

    def query(_, subscription, first, last, *, group_totals):
        assert subscription == SUBSCRIPTION and group_totals
        attempted.append((first, last))
        return ("request_rejected", None) if (last - first).days > 31 else ("no_cost_rows", [])

    monkeypatch.setattr("forecasting.azure_backfill.query_billing", query)
    account = {"id": SUBSCRIPTION, "name": "Azure Test"}
    report = backfill_subscription(account, start, end, store=store, group_totals=True)
    assert attempted == [(start, end), (date(2026, 3, 1), end), (date(2026, 2, 1), date(2026, 3, 1)),
                         (start, date(2026, 2, 1))]
    assert report["queried_days"] == 90 and report["rows"] == 0
    assert backfill_subscription(account, start, end, store=store, group_totals=True)["requests"] == []
