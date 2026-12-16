from datetime import date, timedelta
from decimal import Decimal

from fastapi.testclient import TestClient

from backend import automatic_deployment_estimates as auto, predictive_scans
from backend.connectors.azure_retail_prices import RetailMeter
from backend.deployment_estimates import MeterCharge, quote_meter_charges
from backend.main import app
from forecasting.deployment_evaluation import freeze_estimate


def test_detected_blob_uses_matching_sku_tiers_and_meter_units(monkeypatch):
    def meter(id, name, unit, price, threshold=0):
        return RetailMeter(id, "Storage", "General Block Blob v2", "Hot RA-GRS", name, "westus3", unit,
                           Decimal(price), Decimal(threshold))

    rates = (
        meter("base", "Hot RA-GRS Data Stored", "1 GB/Month", "0.046"),
        meter("tier", "Hot RA-GRS Data Stored", "1 GB/Month", "0.045", 10),
        meter("read", "Hot Read Operations", "10K", "0.02"),
        meter("write", "Hot GRS Write Operations", "10K", "0.10"),
        meter("lrs", "Hot LRS Data Stored", "1 GB/Month", "0.019"),
    )
    monkeypatch.setattr(auto, "find_meters", lambda *args: (rates, False))

    def observed(client, path, namespace, name, aggregate, today, **kwargs):
        timestamp = "2026-12-10T00:00:00Z"
        return [("", timestamp, 20 * auto.GIB)] if name == "BlobCapacity" else [("getblob", timestamp, Decimal(1000))]

    monkeypatch.setattr(auto, "_read_metrics", observed)
    resource = {"sku": {"name": "Standard_RAGRS"}, "kind": "StorageV2", "properties": {"accessTier": "Hot"}}
    lines, configuration, _, _ = auto._storage_quote(None, "/storage", resource, "westus3", date(2026, 12, 11))
    assert [(line.meter.id, line.units) for line in lines] == [("base", 10), ("tier", 10), ("read", 3), ("write", Decimal("0.2"))]
    assert "Standard_RAGRS" in configuration
    assert lines[-1].usage_source.startswith("Planning assumption")
    assert sum(line.meter.rate * line.units for line in lines) == Decimal("0.99")


def test_automatic_quote_for_resize_keeps_existing_cost_out_of_group_comparison(tmp_path, monkeypatch, workspace_user):
    today = date.today().isoformat()
    scan_store = predictive_scans.ScanStore(tmp_path / "auto-estimate.sqlite3")
    monkeypatch.setattr(predictive_scans, "store", scan_store)
    meter = RetailMeter("cpu", "Azure Container Apps", "Container Apps", "Consumption", "Active vCPU",
                        "westeurope", "1 Second", Decimal("0.00003"), Decimal(0))
    monkeypatch.setattr(predictive_scans, "automatic_deployment_quote", lambda _deployment, day, budget, **_:
                        quote_meter_charges([MeterCharge(meter, Decimal(1000000))], day, budget, evidence={}))
    with scan_store.state(update=True) as state:
        state["deployments"] = {"change": {"id": "change", "service": "Azure Container Apps", "change_type": "Update",
            "baseline": {"as_of": today, "first_30_days": 400, "month_end": 450, "model": "Chronos-2", "budget": 500}}}

    client = TestClient(app)
    url = "/intelligence/tenant-scans/deployments/change/auto-estimate"
    response = client.post(url)
    assert response.status_code == 201
    estimate = response.json()
    assert estimate["automatic"] is True
    assert estimate["additional"] is False
    assert estimate["quote"]["first_30_days"] == 30
    assert estimate["quote"]["budget_comparison"]["deployment_only"] is True
    assert estimate["combined_30_days"] is None
    assert client.post(url).status_code == 409


def test_scans_estimate_each_resource_once_and_only_return_costs_above_threshold(tmp_path, monkeypatch, workspace_user):
    today = date(2026, 12, 15)
    store = predictive_scans.ScanStore(tmp_path / "threshold.sqlite3")
    monkeypatch.setattr(predictive_scans, "store", store)
    monkeypatch.setattr(predictive_scans, "business_date", lambda: today)
    monkeypatch.setattr("backend.risks.refresh_risks", lambda *args, **kwargs: None)
    monkeypatch.setattr("backend.budget_warning_report.publish_scan_warnings", lambda *args: None)

    def change(name, *, event=None, service="App Service", hours="10"):
        return {"id": event or name, "resource_id": f"/subscriptions/sub/resourcegroups/group/providers/example/type/{name}",
                "subscription_id": "sub", "change_type": "Create", "changed_on": "2026-12-04",
                "changed_at": f"2026-12-04T{hours}:00:00Z", "scope_id": "sub|group|USD", "service": service}

    existing = change("existing", service="Storage")
    existing["estimate"] = freeze_estimate({}, {"first_30_days": 75, "budget_comparison": None}, today)
    with store.state(update=True) as state:
        state["deployments"] = {existing["id"]: existing}
    catalog = change("catalog", service="Storage")
    high, threshold, low, pending = (change(name) for name in ("high", "threshold", "low", "pending"))
    changes = [change("existing", event="repeat", service="Storage", hours="20"), catalog, high,
               change("high", event="newest", hours="20"), threshold, low, pending]
    history = {day: Decimal(2) for day in (today - timedelta(days=offset) for offset in range(1, 10))}
    days = sorted(history)
    resource_costs = {(high["resource_id"], "USD"): history,
                      (threshold["resource_id"], "USD"): {day: Decimal("1.50" if index < 6 else "2") for index, day in enumerate(days)},
                      (low["resource_id"], "USD"): {day: Decimal(1) for day in days}}
    calls = []
    scan_skips = []

    def scan(_today, period, *, estimated_resources):
        scan_skips.append(estimated_resources)
        return {"period": period, "forecast_start": today, "rows": [], "pilot_reported": {}, "warning_verified_costs": {},
                "deployment_changes": changes, "resource_billing_available": ["sub"], "pilot_actuals": {},
                "pilot_resource_reported": resource_costs, "pilot_resource_settled": {}}

    def quote(deployment, _today, _budget, *, explain):
        assert explain is False
        calls.append(deployment["id"])
        return {"first_30_days": 80, "budget_comparison": None}

    monkeypatch.setattr(predictive_scans, "run_scan", scan)
    monkeypatch.setattr(predictive_scans, "automatic_deployment_quote", quote)
    client = TestClient(app)
    predictive_scans._run_due_scan()
    first = client.get("/intelligence/tenant-scans").json()
    assert [row["id"] for row in first["deployments"]] == ["catalog", "existing", "newest"]
    assert first["deployment_estimation"] == {"threshold": 50, "estimated": 5, "pending": 1}
    assert first["deployments"][-1]["estimate"]["quote"]["billing_basis"]["amount"] == 18

    assert client.post("/intelligence/tenant-scans", json={"period": 30}).status_code == 202
    predictive_scans._run_due_scan()
    assert calls == ["catalog"]
    assert scan_skips[0] == {existing["resource_id"]}
    assert scan_skips[1] == {row["resource_id"] for row in (existing, catalog, high, threshold, low)}
    assert client.get("/intelligence/tenant-scans").json()["deployments"] == first["deployments"]
    assert client.post("/intelligence/tenant-scans/deployments/repeat/auto-estimate").status_code == 409
