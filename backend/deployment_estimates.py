"""Estimate deployment costs from Azure's catalog and a saved resource group forecast."""

import os
from calendar import monthrange
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from subprocess import SubprocessError
from typing import Annotated

import httpx
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, StringConstraints, model_validator

from backend.budget_warning_report import PROJECTED_NEAR_BUDGET_RATIO, budget_warning_report
from backend.connectors.azure_retail_prices import RETAIL_DOC, RetailMeter, VmRate, find_meters, lookup_linux_vm_rate
from backend.connectors.azure_vm_catalog import REGION_PATTERN, VM_SIZE_PATTERN, list_regions, list_sizes
from backend.connectors.microsoft_billing_docs import explain_azure_billing, explain_vm_billing
from backend.database import DATA_MODE

router = APIRouter(prefix="/intelligence", tags=["deployment estimates"])
BILLING_DOC = "https://learn.microsoft.com/azure/virtual-machines/states-billing"
SAMPLE_BUDGET_ID = "demo-vm-budget"
SAMPLE_SKU = "Standard_D2s_v5"
SAMPLE_REGION = "westeurope"
SAMPLE_RATE = VmRate(Decimal("0.12"), "Sample Linux VM compute", None, None)
SAMPLE_BASELINE = {"budget": 500, "projected_spend": 490, "model": "Sample cost forecast"}
SAMPLE_REGIONS = {SAMPLE_REGION: "West Europe", "southafricanorth": "South Africa North"}
SAMPLE_VM_SIZES = {
    SAMPLE_REGION: {SAMPLE_SKU: ("2 vCPU · 8 GiB", SAMPLE_RATE),
                    "Standard_D4s_v5": ("4 vCPU · 16 GiB", VmRate(Decimal("0.24"), "Sample Linux VM compute", None, None))},
    "southafricanorth": {SAMPLE_SKU: ("2 vCPU · 8 GiB", VmRate(Decimal("0.15"), "Sample Linux VM compute", None, None))},
}
SAMPLE_METERS = (
    RetailMeter("sample-blob-storage", "Storage", "Blob Storage", "Hot LRS", "Hot LRS Data Stored",
                SAMPLE_REGION, "1 GB/Month", Decimal("0.025"), Decimal(0)),
    RetailMeter("sample-blob-writes", "Storage", "Blob Storage", "Hot LRS", "Hot LRS Write Operations",
                SAMPLE_REGION, "10K", Decimal("0.06"), Decimal(0)),
    RetailMeter("sample-container-cpu", "Azure Container Apps", "Container Apps", "Consumption", "Active vCPU",
                SAMPLE_REGION, "1 Second", Decimal("0.00003"), Decimal(0)),
    RetailMeter("sample-sql-compute", "SQL Database", "SQL Database", "General Purpose", "Compute vCore",
                SAMPLE_REGION, "1 Hour", Decimal("0.12"), Decimal(0)),
    RetailMeter("sample-sa-blob-storage", "Storage", "Blob Storage", "Hot LRS", "Hot LRS Data Stored",
                "southafricanorth", "1 GB/Month", Decimal("0.032"), Decimal(0)),
    *(RetailMeter(f"sample-{region}-{sku.lower().replace('_', '-')}", "Virtual Machines", "Virtual Machines Dsv5 Series", sku,
                  sku.removeprefix("Standard_").replace("_", " ") + " Linux", region, "1 Hour", rate.hourly, Decimal(0))
      for region, sizes in SAMPLE_VM_SIZES.items() for sku, (_, rate) in sizes.items()),
)
MeterSearch = Annotated[str, StringConstraints(min_length=2, max_length=100, strip_whitespace=True)]


class BudgetInputs(BaseModel):
    budget_id: str | None = Field(default=None, max_length=250)
    additional_to_forecast: bool = False
    explain: bool = False

    @model_validator(mode="after")
    def confirm_incremental_spend(self):
        if self.budget_id and not self.additional_to_forecast:
            raise ValueError("Confirm the deployment cost is additional to the selected forecast.")
        return self


class EstimateInput(BudgetInputs):
    sku: str = Field(pattern=VM_SIZE_PATTERN)
    region: str = Field(pattern=REGION_PATTERN)
    quantity: int = Field(ge=1, le=10000)
    billable_hours_per_day: Decimal = Field(gt=0, le=24, decimal_places=2)


class MeterUsage(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9-]{1,64}$")
    region: str = Field(pattern=REGION_PATTERN)
    search: MeterSearch
    units_30_days: Decimal = Field(gt=0, le=1000000000000000, decimal_places=6)
    units_through_month_end: Decimal | None = Field(default=None, ge=0, le=1000000000000000, decimal_places=6)


class MeterEstimateInput(BudgetInputs):
    meters: list[MeterUsage] = Field(min_length=1, max_length=25)

    @model_validator(mode="after")
    def unique_meters(self):
        if len({meter.id for meter in self.meters}) != len(self.meters):
            raise ValueError("Add each pricing meter and tier once, with its total expected usage.")
        return self


@dataclass(frozen=True)
class MeterCharge:
    meter: RetailMeter
    units: Decimal
    month_units: Decimal | None = None
    usage_source: str | None = None


def _dollars(amount: Decimal) -> float:
    return float(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _month_window(today: date) -> tuple[date, int]:
    month_end = today.replace(day=monthrange(today.year, today.month)[1])
    return month_end, (month_end - today).days + 1


def _budget_baseline(budget_id: str | None, today: date, demo: bool) -> dict | None:
    if not budget_id:
        return None
    if demo:
        if budget_id != SAMPLE_BUDGET_ID:
            raise HTTPException(409, "Select the sample resource group budget.")
        return SAMPLE_BASELINE
    report = budget_warning_report(today)
    baseline = next((row for row in report["rows"] if row["id"] == budget_id
                     and row["projected_spend"] is not None and row["currency"] == "USD"), None)
    if report["status"] != "current" or baseline is None:
        raise HTTPException(409, "Refresh the resource group budget forecast before combining these estimates.")
    return baseline


def _compare_budget(remaining: Decimal, baseline: dict | None) -> dict | None:
    if baseline is None:
        return None
    forecast = Decimal(str(baseline["projected_spend"]))
    budget = Decimal(str(baseline["budget"]))
    after_deployment = forecast + remaining
    ratio = after_deployment / budget
    deployment_only = baseline.get("deployment_only", False)
    status = "over_budget" if ratio >= 1 else "near_budget" if ratio >= PROJECTED_NEAR_BUDGET_RATIO else (
        "group_forecast_unavailable" if deployment_only else "within_budget"
    )
    return {"method": baseline["model"], "baseline": None if deployment_only else _dollars(forecast), "budget": _dollars(budget),
            "combined": _dollars(after_deployment), "status": status, "deployment_only": deployment_only,
            "budget_source": baseline.get("budget_source")}


def estimate_costs(inputs: EstimateInput, rate: VmRate, today: date, baseline: dict | None) -> dict:
    daily = rate.hourly * inputs.quantity * inputs.billable_hours_per_day
    month_end, remaining_days = _month_window(today)
    remaining = daily * remaining_days
    return {
        "sku": inputs.sku, "region": inputs.region, "quantity": inputs.quantity,
        "billable_hours_per_day": float(inputs.billable_hours_per_day), "hourly_rate": float(rate.hourly),
        "meter": rate.meter, "meter_id": rate.meter_id, "effective_from": rate.rate_effective_from,
        "currency": "USD", "days_remaining": remaining_days, "period_end": month_end,
        "first_30_days": _dollars(daily * 30), "through_month_end": _dollars(remaining),
        "budget_comparison": _compare_budget(remaining, baseline),
    }


@router.get("/deployment-catalog")
def deployment_catalog(region: Annotated[str | None, Query(pattern=REGION_PATTERN)] = None):
    if DATA_MODE == "demo":
        if region is None:
            return [{"value": code, "label": name} for code, name in SAMPLE_REGIONS.items()]
        return [{"value": sku, "label": f"{sku} · {specs}"}
                for sku, (specs, _) in SAMPLE_VM_SIZES.get(region, {}).items()]

    subscription_id = os.getenv("ZIG_AZURE_SUBSCRIPTION_ID")
    if not subscription_id:
        raise HTTPException(503, "Configure an Azure subscription to load the VM catalog.")
    try:
        return list_sizes(subscription_id, region) if region else list_regions(subscription_id)
    except (httpx.HTTPError, OSError, RuntimeError, SubprocessError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(503, "The Azure catalog could not load. Check the service principal's read access and retry.") from exc


@router.post("/deployment-estimates")
def vm_deployment_estimate(inputs: EstimateInput):
    today = date.today()
    demo = DATA_MODE == "demo"
    baseline = _budget_baseline(inputs.budget_id, today, demo)
    if demo:
        sample_size = SAMPLE_VM_SIZES.get(inputs.region, {}).get(inputs.sku)
        if sample_size is None:
            raise HTTPException(422, "Select a VM size available in the sample region.")
        _, rate = sample_size
    else:
        try:
            rate = lookup_linux_vm_rate(inputs.sku, inputs.region, today)
        except (httpx.HTTPError, KeyError, TypeError) as exc:
            raise HTTPException(503, "Azure retail pricing is unavailable. Try the price lookup again.") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    evidence = explain_vm_billing(inputs.sku) if inputs.explain and not demo else {"status": "not_requested"}
    return {
        **estimate_costs(inputs, rate, today, baseline), "sample": demo, "explanation": evidence,
        "pricing_source": RETAIL_DOC, "billing_source": BILLING_DOC,
    }


def _meters(region: str, search: str, today: date, demo: bool) -> tuple[tuple[RetailMeter, ...], bool]:
    search = search.strip()
    if len(search) < 2:
        raise HTTPException(422, "Enter at least two characters to search Azure pricing.")
    if demo:
        term = search.casefold()
        return tuple(meter for meter in SAMPLE_METERS if meter.region == region and term in
                     f"{meter.service} {meter.product} {meter.sku} {meter.name}".casefold()), False
    try:
        return find_meters(region, search, today)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 429:
            delay = exc.response.headers.get("Retry-After", "")
            wait = f" in {delay} seconds" if delay.isdecimal() else " in a moment"
            raise HTTPException(503, f"Azure is rate limiting the price catalog. Retry{wait}.") from exc
        raise HTTPException(503, "Azure retail pricing is unavailable. Try again.") from exc
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(503, "Azure retail pricing is unavailable. Try again.") from exc


@router.get("/deployment-meters")
def deployment_meters(region: Annotated[str, Query(pattern=REGION_PATTERN)], search: Annotated[str, Query(min_length=2, max_length=100)]):
    meters, truncated = _meters(region, search, date.today(), DATA_MODE == "demo")
    return {"meters": [asdict(meter) for meter in meters], "truncated": truncated}


@router.post("/deployment-meter-estimates")
def deployment_meter_estimate(inputs: MeterEstimateInput):
    today = date.today()
    demo = DATA_MODE == "demo"
    baseline = _budget_baseline(inputs.budget_id, today, demo)
    return estimate_meter_costs(inputs, today, baseline, demo=demo)


def estimate_meter_costs(inputs: MeterEstimateInput, today: date, baseline: dict | None, *, demo: bool) -> dict:
    catalogs = {}
    charges = []
    for usage in inputs.meters:
        key = (usage.region, usage.search)
        if key not in catalogs:
            meters, _ = _meters(*key, today, demo)
            catalogs[key] = {meter.id: meter for meter in meters}
        meter = catalogs[key].get(usage.id)
        if meter is None:
            raise HTTPException(409, "A selected meter changed in Azure’s catalog. Search for it again.")
        charges.append(MeterCharge(meter, usage.units_30_days, usage.units_through_month_end))

    services = sorted({charge.meter.service for charge in charges})
    evidence = explain_azure_billing(services) if inputs.explain and not demo else {"status": "not_requested"}
    return quote_meter_charges(charges, today, baseline, demo=demo, evidence=evidence)


def quote_meter_charges(charges: list[MeterCharge], today: date, baseline: dict | None, *, demo: bool, evidence: dict) -> dict:
    month_end, days_remaining = _month_window(today)
    total = Decimal(0)
    remaining = Decimal(0)
    lines = []
    for charge in charges:
        meter = charge.meter
        units_remaining = charge.month_units
        if units_remaining is None:
            units_remaining = charge.units * days_remaining / 30
        first_30_days = charge.units * meter.rate
        month_cost = units_remaining * meter.rate
        total += first_30_days
        remaining += month_cost
        lines.append({**asdict(meter), "units_30_days": charge.units, "usage_source": charge.usage_source,
                      "first_30_days": _dollars(first_30_days), "through_month_end": _dollars(month_cost)})

    return {"lines": lines, "first_30_days": _dollars(total), "first_30_days_precise": float(total),
            "through_month_end": _dollars(remaining),
            "period_end": month_end, "budget_comparison": _compare_budget(remaining, baseline),
            "sample": demo, "pricing_source": RETAIL_DOC, "explanation": evidence}
