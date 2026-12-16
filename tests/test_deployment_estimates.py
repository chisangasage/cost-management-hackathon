import json
from datetime import date
from decimal import Decimal

import httpx
from fastapi.testclient import TestClient

from backend import deployment_estimates as estimates
from backend.connectors import azure_retail_prices, azure_vm_catalog, microsoft_billing_docs
from backend.main import app


VM_INPUTS = {"sku": "Standard_D2s_v5", "region": "westeurope", "quantity": 2,
             "billable_hours_per_day": 8, "budget_id": "test-budget", "additional_to_forecast": True}


def test_live_deployment_adds_only_future_compute_and_survives_unavailable_explanation(monkeypatch, workspace_user):
    monkeypatch.setattr(estimates, "budget_warning_report", lambda today: {
        "status": "current", "rows": [{"id": "test-budget", "currency": "USD", "projected_spend": 180,
                                      "budget": 200, "model": "Chronos-2"}],
    })
    rate = azure_retail_prices.VmRate(Decimal("0.10"), "D2s v5", "meter-test", date(2026, 1, 1))
    monkeypatch.setattr(estimates, "lookup_linux_vm_rate", lambda sku, region, today: rate)
    monkeypatch.setattr(estimates, "explain_vm_billing", lambda sku: {"status": "unavailable"})

    client = TestClient(app)
    response = client.post("/intelligence/deployment-estimates", json={**VM_INPUTS, "explain": True})
    duplicate = client.post("/intelligence/deployment-estimates", json={**VM_INPUTS, "additional_to_forecast": False})

    assert response.status_code == 200
    assert duplicate.status_code == 422
    result = response.json()
    assert result["explanation"]["status"] == "unavailable"
    assert result["first_30_days"] == 48
    assert result["budget_comparison"]["combined"] == 180 + result["through_month_end"]
    assert result["meter_id"] == "meter-test"


def test_price_catalog_ignores_other_billing_options(monkeypatch):
    meter = {"type": "Consumption", "currencyCode": "USD", "serviceName": "Virtual Machines",
             "armSkuName": VM_INPUTS["sku"], "armRegionName": VM_INPUTS["region"], "unitOfMeasure": "1 Hour",
             "isPrimaryMeterRegion": True, "tierMinimumUnits": 0, "productName": "Virtual Machines Dsv5 Series",
             "meterName": "D2s v5", "meterId": "compute", "retailPrice": 0.109, "effectiveStartDate": "2024-02-01"}
    request = httpx.Request("GET", azure_retail_prices.RETAIL_ENDPOINT)
    items = [meter, {**meter, "meterName": "D2s v5 Spot", "meterId": "spot", "retailPrice": 0.03},
             {**meter, "productName": "Virtual Machines Dsv5 Series Windows", "meterId": "windows", "retailPrice": 0.19},
             {**meter, "retailPrice": 0.14, "effectiveStartDate": "2027-01-01"}]
    monkeypatch.setattr(httpx, "get", lambda *args, **kw: httpx.Response(200, json={"Items": items}, request=request))
    rate = azure_retail_prices.lookup_linux_vm_rate(VM_INPUTS["sku"], VM_INPUTS["region"], date(2026, 12, 10))
    assert rate.hourly == Decimal("0.109")
    assert rate.meter_id == "compute"


def test_multi_meter_estimate_uses_catalog_units_and_rates(monkeypatch, workspace_user):
    rates = (
        azure_retail_prices.RetailMeter("storage", "Storage", "Blob Storage", "Hot LRS", "Storage",
                                      "westeurope", "1 GB/Month", Decimal("0.025"), Decimal(0)),
        azure_retail_prices.RetailMeter("writes", "Storage", "Blob Storage", "Hot LRS", "Write Operations",
                                      "westeurope", "10K", Decimal("0.06"), Decimal(0)),
    )
    monkeypatch.setattr(estimates, "find_meters", lambda *_: (rates, False))
    monkeypatch.setattr(estimates, "budget_warning_report", lambda today: {
        "status": "current", "rows": [{"id": "test-budget", "currency": "USD", "projected_spend": 490,
                                      "budget": 500, "model": "Chronos-2"}],
    })
    client = TestClient(app)
    catalog = client.get("/intelligence/deployment-meters", params={"region": "westeurope", "search": "Storage"}).json()
    meters = {meter["id"]: meter for meter in catalog["meters"]}
    assert meters["storage"]["unit"] == "1 GB/Month"
    assert meters["writes"]["unit"] == "10K"
    response = client.post("/intelligence/deployment-meter-estimates", json={
        "budget_id": "test-budget", "additional_to_forecast": True,
        "meters": [
            {"id": "storage", "region": "westeurope", "search": "Storage",
             "units_30_days": 1000, "units_through_month_end": 400, "rate": 0},
            {"id": "writes", "region": "westeurope", "search": "Storage",
             "units_30_days": 6, "units_through_month_end": 0},
        ],
    })

    assert response.status_code == 200
    quote = response.json()
    assert quote["first_30_days"] == 25.36
    assert quote["through_month_end"] == 10
    assert quote["budget_comparison"]["combined"] == 500
    assert quote["budget_comparison"]["status"] == "over_budget"


def test_retail_meter_identity_distinguishes_tiers_and_keeps_published_zero_rate():
    item = {"type": "Consumption", "currencyCode": "USD", "armRegionName": "westeurope",
            "effectiveStartDate": "2025-01-01", "retailPrice": 0, "meterId": "requests", "productId": "apps",
            "skuId": "sku", "unitOfMeasure": "1M", "serviceName": "Azure Container Apps",
            "productName": "Container Apps", "skuName": "Consumption", "meterName": "Requests"}
    today = date(2026, 12, 11)
    free = azure_retail_prices._retail_meter(item, "westeurope", today)
    paid = azure_retail_prices._retail_meter({**item, "tierMinimumUnits": 2000000, "retailPrice": 0.4}, "westeurope", today)
    assert free.rate == 0
    assert paid.tier_minimum == 2000000
    assert paid.id != free.id
    assert azure_retail_prices._retail_meter({**item, "effectiveStartDate": "2027-01-01"}, "westeurope", today) is None


def test_vm_catalog_filters_location_restrictions_and_shows_constrained_vcpus(monkeypatch, workspace_user):
    monkeypatch.setenv("ZIG_AZURE_SUBSCRIPTION_ID", "test-subscription")
    sku = {"name": "Standard_E64-16s_v3", "resourceType": "virtualMachines", "locations": ["westeurope"],
           "capabilities": [{"name": "vCPUs", "value": "64"}, {"name": "vCPUsAvailable", "value": "16"},
                            {"name": "MemoryGB", "value": "432"}]}
    excluded = {**sku, "name": "Standard_E64s_v3", "restrictions": [{"type": "Location", "values": ["WestEurope"]}]}
    monkeypatch.setattr(azure_vm_catalog, "_list_catalog", lambda *args: [sku, excluded])

    response = TestClient(app).get("/intelligence/deployment-catalog", params={"region": "westeurope"})

    assert response.status_code == 200
    assert response.json() == [{"value": "Standard_E64-16s_v3", "label": "Standard_E64-16s_v3 · 16 vCPU · 432 GiB"}]
    assert estimates.EstimateInput(**{**VM_INPUTS, "sku": "Standard_E64-16s_v3"}).sku == sku["name"]


def test_llm_notes_require_a_document_returned_by_microsoft_search(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("ZIG_PRICING_LLM_MODEL", "test-model")
    trusted = "https://learn.microsoft.com/azure/virtual-machines/states-billing"
    unsupported = "https://learn.microsoft.com/azure/unrelated-page"

    def answer(url, **kwargs):
        payload = kwargs["json"]
        assert payload["tools"][0]["allowed_tools"] == ["microsoft_docs_search"]
        assert "resourc" not in payload["input"].lower()
        return httpx.Response(200, request=httpx.Request("POST", url), json={"output": [
            {"type": "mcp_call", "output": json.dumps({"url": trusted})},
            {"type": "message", "content": [{"type": "output_text", "text": json.dumps({
                "note": "Check VM power states and disk billing.", "source_urls": [trusted, unsupported],
            })}]},
        ]})

    monkeypatch.setattr(httpx, "post", answer)
    assert microsoft_billing_docs.explain_vm_billing(VM_INPUTS["sku"])["source_urls"] == [trusted]
