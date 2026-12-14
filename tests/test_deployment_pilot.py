from datetime import date, timedelta
from decimal import Decimal

from fastapi.testclient import TestClient

from backend import predictive_scans
from backend.main import app
from forecasting.azure_actual_export import actual_export
from forecasting.data import Scope, day_range
from forecasting.deployment_changes import parse_deployment_changes
from forecasting.deployment_evaluation import comparison_summary, reconcile_forecast


def test_pilot_ignores_container_environment_and_tags_in_change_records():
    event = {"id": "change", "target": "/subscriptions/my-sub/resourcegroups/dev/providers/microsoft.app/containerapps/app",
             "resourceType": "microsoft.app/containerapps", "resourceName": "app", "resourceGroup": "dev",
             "changeType": "Update", "changedAt": "2026-12-11T10:00:00Z", "location": "westeurope"}
    assert parse_deployment_changes([{**event, "changedPaths": ["tags.owner", "properties.template.containers.0.env"]}],
                                    "my-sub", "Azure") == []
    changes = parse_deployment_changes([{**event, "changedPaths": ["properties.template.scale.maxReplicas"]}], "my-sub", "Azure")
    assert changes[0]["service"] == "Azure Container Apps"
    assert changes[0]["changed_on"] == "2026-12-11"


def test_freezes_paired_forecast_and_checks_complete_billing(tmp_path, monkeypatch):
    today = date.today()
    scan_store = predictive_scans.ScanStore(tmp_path / "pilot.sqlite3")
    monkeypatch.setattr(predictive_scans, "store", scan_store)
    monkeypatch.setattr(predictive_scans, "DATA_MODE", "demo")
    with scan_store.state(update=True) as state:
        state["deployments"] = {
            "change": {"id": "change", "scope_id": "demo|dev|USD",
                       "baseline": {"as_of": today.isoformat(), "first_30_days": 300,
                                    "month_end": 300, "budget": 400, "model": "Chronos-2"}},
            "cold": {"id": "cold", "scope_id": "demo|new|USD",
                     "baseline": {"as_of": today.isoformat(), "first_30_days": None, "month_end": None,
                                  "budget": 125, "model": None, "budget_source": "Workspace default"}},
        }
    client = TestClient(app)
    inputs = {"additional_to_forecast": True, "meters": [{"id": "sample-blob-storage", "region": "westeurope",
              "search": "Storage", "units_30_days": 8000, "units_through_month_end": 5000}]}
    url = "/intelligence/tenant-scans/deployments/change/estimate"
    response = client.post(url, json=inputs)
    assert response.status_code == 201
    assert response.json()["combined_30_days"] == 500
    assert response.json()["quote"]["budget_comparison"]["status"] == "over_budget"
    assert client.post(url, json=inputs).status_code == 409
    cold = client.post("/intelligence/tenant-scans/deployments/cold/estimate", json=inputs)
    assert cold.status_code == 201
    assert cold.json()["combined_30_days"] is None
    assert cold.json()["quote"]["budget_comparison"]["deployment_only"] is True
    assert cold.json()["quote"]["budget_comparison"]["status"] == "over_budget"

    with scan_store.state() as state:
        row = state["deployments"]["change"]
    actuals = {day: Decimal(15) for day in day_range(today, 30)}
    assert "actual_30_days" not in reconcile_forecast(row, {day: value for day, value in actuals.items() if day != today})
    row["evaluation"] = reconcile_forecast(row, actuals)
    assert row["evaluation"]["actual_30_days"] == 450
    summary = comparison_summary([row, {**row, "id": "another-change"}])
    assert summary == {"paired_windows": 1, "baseline_wape": 33.33, "combined_wape": 11.11}


def test_azure_export_scores_only_covered_and_settled_days(tmp_path, monkeypatch):
    today = date(2026, 12, 11)
    sub = "00000000-0000-4000-8000-000000000000"
    path = tmp_path / "actual-cost.csv"
    path.write_text("SubscriptionId,ResourceGroup,Date,CostInBillingCurrency,BillingCurrencyCode\n"
                    f"{sub},dev,2026-12-08,3.4,USD\n"
                    f"{sub},another,2026-12-09,2.1,USD\n"
                    f"{sub},dev,2026-12-10,4,USD\n", encoding="utf-8")
    monkeypatch.setenv("ZIG_AZURE_ACTUAL_COST_CSV", str(path))
    monkeypatch.setenv("ZIG_AZURE_SETTLED_THROUGH", "2026-12-09")
    observed, settled = actual_export(today)
    scope = Scope(sub, "dev", "USD")
    assert observed[scope][today - timedelta(days=1)] == Decimal("4")
    assert settled[scope] == {date(2026, 12, 8): Decimal("3.4"), date(2026, 12, 9): Decimal(0)}
