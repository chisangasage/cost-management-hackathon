from datetime import date, timedelta
from decimal import Decimal

import httpx
from fastapi.testclient import TestClient

from backend import deployment_verification, predictive_scans
from backend import deployment_estimates
from backend.connectors.azure_retail_prices import RetailMeter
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


def test_watchlist_discovers_any_azure_resource_type_without_inventory_metadata():
    vm = {"id": "vm-create", "targetId": "/subscriptions/My-Sub/resourceGroups/Dev/providers/Microsoft.Compute/virtualMachines/TestVM",
          "resourceType": "Microsoft.Compute/virtualMachines", "changeType": "Create", "changedAt": "2026-12-11T10:00:00Z"}
    database = {**vm, "id": "db-create", "resourceType": "Microsoft.Sql/servers/databases", "location": "CentralUS",
                "targetId": "/subscriptions/My-Sub/resourceGroups/Dev/providers/Microsoft.Sql/servers/TestServer/databases/TestDB"}
    custom = {**vm, "id": "custom-create", "resourceType": "Microsoft.Example/widgets",
              "targetId": "/subscriptions/My-Sub/providers/Microsoft.Example/widgets/TestWidget"}
    foreign = {**vm, "targetId": vm["targetId"].replace("My-Sub", "Another-Sub")}
    update = {**vm, "id": "vm-update", "changeType": "Update", "changedPaths": [
        "tags.Owner", "properties.provisioningState", "properties.hardwareProfile.vmSize",
    ]}
    tags_only = {**update, "id": "tags", "changedPaths": ["tags.Owner"]}
    rows = parse_deployment_changes([vm, database, custom, foreign, update, tags_only], "my-sub", "Azure")
    assert [(row["resource"], row["service"], row["region"]) for row in rows] == [
        ("TestVM", "Virtual Machines", None), ("TestDB", "SQL Database", "centralus"),
        ("TestWidget", "microsoft.example/widgets", None), ("TestVM", "Virtual Machines", None),
    ]
    assert rows[0]["resource_group"] == "Dev"
    assert rows[2]["resource_group"] == ""
    assert rows[3]["changed_paths"] == ["properties.hardwareProfile.vmSize"]


def test_freezes_paired_forecast_and_checks_complete_billing(tmp_path, monkeypatch, workspace_user):
    today = date.today()
    scan_store = predictive_scans.ScanStore(tmp_path / "pilot.sqlite3")
    monkeypatch.setattr(predictive_scans, "store", scan_store)
    meter = RetailMeter("storage", "Storage", "Blob Storage", "Hot LRS", "Data Stored",
                        "westeurope", "1 GB/Month", Decimal("0.025"), Decimal(0))
    monkeypatch.setattr(deployment_estimates, "find_meters", lambda *_: ((meter,), False))
    with scan_store.state(update=True) as state:
        state["deployments"] = {
            "change": {"id": "change", "scope_id": "tenant|dev|USD", "service": "Virtual Machines", "changed_at": "2026-12-11T10:00:00Z",
                       "baseline": {"as_of": today.isoformat(), "first_30_days": 300,
                                    "month_end": 300, "budget": 400, "model": "Chronos-2"}},
            "cold": {"id": "cold", "scope_id": "tenant|new|USD", "service": "Storage", "changed_at": "2026-12-10T10:00:00Z",
                     "baseline": {"as_of": today.isoformat(), "first_30_days": None, "month_end": None,
                                  "budget": 125, "model": None, "budget_source": "Workspace default"}},
        }
    client = TestClient(app)
    initial = client.get("/intelligence/tenant-scans").json()
    assert initial["deployments"] == []
    assert initial["deployment_estimation"]["pending"] == 2
    inputs = {"additional_to_forecast": True, "meters": [{"id": "storage", "region": "westeurope",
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
    rows = client.get("/intelligence/tenant-scans").json()["deployments"]
    assert {row["id"] for row in rows} == {"change", "cold"}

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


def test_verifies_app_service_forecast_against_meter_and_platform_prices(tmp_path, monkeypatch, workspace_user):
    subscription = "00000000-0000-4000-8000-000000000000"
    resource = f"/subscriptions/{subscription}/resourcegroups/dev/providers/microsoft.web/serverfarms/plan"
    start, through = date(2026, 11, 15), date(2026, 12, 14)
    store = predictive_scans.ScanStore(tmp_path / "verify-plan.sqlite3")
    monkeypatch.setattr(predictive_scans, "store", store)
    estimate = {"quote": {"first_30_days": 234.52, "billing_basis": {
        "from": start.isoformat(), "through": through.isoformat(), "days": 30, "amount": 234.52,
    }}}
    with store.state(update=True) as state:
        state["deployments"] = {"plan-change": {"id": "plan-change", "resource_id": resource,
                                                 "subscription_id": subscription, "estimate": estimate}}

    def reported(sub, path, first, last, _window):
        assert (sub, path, first, last) == (subscription, resource, start, through)
        columns = [{"name": name} for name in ("PreTaxCost", "UsageQuantity", "UsageDate", "Meter", "Product", "Currency")]
        rows = [[7.872, 24, int(day.strftime("%Y%m%d")), "P1 v3 App", "App Service Premium v3", "USD"] for day in day_range(start, 31)]
        rows.append([500, 24, 20261115, "P1 v3 App", "App Service Premium v3", "CAD"])
        return deployment_verification.summarize_meter_costs([{"properties": {"columns": columns, "rows": rows}}], first, last)

    monkeypatch.setattr(deployment_verification, "_verify_billing", reported)
    monkeypatch.setattr(deployment_verification, "azure_token", lambda sub: "test-token")
    monkeypatch.setattr(deployment_verification.httpx, "get", lambda *args, **kwargs: httpx.Response(200,
        request=httpx.Request("GET", "https://management.azure.com"), json={"sku": {"name": "P1v3", "capacity": 1},
            "location": "Canada Central", "properties": {"reserved": False, "numberOfWorkers": 1}}))

    def prices(region, sku, _today):
        assert (region, sku) == ("canadacentral", "P1v3")
        return {platform: RetailMeter(platform, "Azure App Service", f"App Service {platform}", "P1 v3", "P1 v3 App",
                                     region, "1 Hour", Decimal(cost), Decimal(0))
                for platform, cost in (("Windows", ".328"), ("Linux", ".168"))}

    monkeypatch.setattr(deployment_verification, "app_service_rates", prices)
    deployment_verification._verify_app_service_plan.cache_clear()
    try:
        response = TestClient(app).get("/intelligence/tenant-scans/deployments/plan-change/verification")
        assert response.status_code == 200
        payload = response.json()
        assert payload["billing"]["total"] == 236.16
        assert payload["billing"]["change_since_forecast"] == 1.64
        assert payload["billing"]["meters"][0]["usage"] == 720
        assert payload["billing"]["meters"][0]["effective_rate"] == .328
        assert payload["app_service"]["platform"] == "Windows"
        assert payload["app_service"]["current_plan_30_days"] == 236.16
        assert {row["platform"]: row["one_worker_730_hours"] for row in payload["app_service"]["rates"]} == {"Windows": 239.44, "Linux": 122.64}
        with store.state() as state:
            assert state["deployments"]["plan-change"]["estimate"] == estimate
    finally:
        deployment_verification._verify_app_service_plan.cache_clear()
