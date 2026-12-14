from datetime import date
from decimal import Decimal

from fastapi.testclient import TestClient

from backend import automatic_deployment_estimates as auto, predictive_scans
from backend.connectors.azure_retail_prices import RetailMeter
from backend.main import app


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


def test_automatic_quote_for_resize_keeps_existing_cost_out_of_group_comparison(tmp_path, monkeypatch):
    today = date.today().isoformat()
    scan_store = predictive_scans.ScanStore(tmp_path / "auto-estimate.sqlite3")
    monkeypatch.setattr(predictive_scans, "store", scan_store)
    monkeypatch.setattr(predictive_scans, "DATA_MODE", "demo")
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
