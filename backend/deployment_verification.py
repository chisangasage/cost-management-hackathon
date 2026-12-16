"""Verify saved forecasts against Azure billing and current App Service retail rates."""

import re
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import lru_cache

import httpx

from backend.connectors.azure_costs import AzureCostConnector
from backend.connectors.azure_identity import ARM, AzureIdentityError, azure_token
from backend.connectors.azure_retail_prices import app_service_rates


def _money(amount: Decimal) -> Decimal:
    return round(amount, 2)


def summarize_meter_costs(pages: list[dict], start: date, through: date) -> dict:
    costs = defaultdict(Decimal)
    quantities = defaultdict(Decimal)
    missing_quantity = set()
    days = set()
    for page in pages:
        data = page.get("properties", {})
        if not data.get("rows"):
            continue
        columns = {item["name"].casefold(): index for index, item in enumerate(data["columns"])}
        amount_key = next(key for key in ("pretaxcost", "costinbillingcurrency", "cost") if key in columns)
        quantity_index = columns.get("usagequantity")
        for values in data["rows"]:
            raw_date = str(values[columns["usagedate"]])
            day = datetime.strptime(raw_date, "%Y%m%d").date() if raw_date.isdigit() else date.fromisoformat(raw_date[:10])
            if not start <= day <= through or values[columns["currency"]] != "USD":
                continue
            days.add(day)
            key = (values[columns["meter"]] or "Unassigned meter", values[columns["product"]] or "Unassigned product")
            costs[key] += Decimal(str(values[columns[amount_key]]))
            if quantity_index is not None and values[quantity_index] is not None:
                quantities[key] += Decimal(str(values[quantity_index]))
            else:
                missing_quantity.add(key)

    meters = []
    for (meter, product), amount in sorted(costs.items(), key=lambda item: (-item[1], item[0])):
        usage = quantities.get((meter, product)) if (meter, product) not in missing_quantity else None
        meters.append({"meter": meter, "product": product, "cost": _money(amount), "usage": usage,
                       "effective_rate": round(amount / usage, 8) if usage and usage > 0 else None})
    return {"status": "verified" if days else "no_data", "total": _money(sum(costs.values(), Decimal(0))) if days else None,
            "days": len(days), "meters": meters}


@lru_cache(maxsize=128)
def _verify_billing(subscription: str, resource: str, start: date, through: date, refresh_window: int) -> dict:
    with httpx.Client(timeout=12) as client:
        connector = AzureCostConnector(subscription, client=client)
        try:
            pages = connector.fetch_resource_meter_costs(start, through + timedelta(days=1), resource, include_quantity=True)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 400:
                raise
            pages = connector.fetch_resource_meter_costs(start, through + timedelta(days=1), resource, include_quantity=False)
    return summarize_meter_costs(pages, start, through)


@lru_cache(maxsize=128)
def _verify_app_service_plan(subscription: str, resource: str, today: date, refresh_window: int) -> dict:
    response = httpx.get(ARM + resource, params={"api-version": "2024-11-01"},
                         headers={"Authorization": f"Bearer {azure_token(subscription)}"}, timeout=10)
    response.raise_for_status()
    plan = response.json()
    props, sku = plan["properties"], plan["sku"]
    reserved = props.get("reserved")
    platform = "Linux" if reserved is True else "Windows" if reserved is False else None
    workers = props.get("numberOfWorkers") or sku.get("capacity")
    workers = workers if type(workers) is int and workers > 0 else None
    location = plan["location"]
    try:
        rates = app_service_rates(re.sub(r"\s+", "", location).casefold(), sku["name"], today)
    except (httpx.HTTPError, KeyError, TypeError, ValueError, ArithmeticError):
        rates = {}
    variants = [{"platform": name, "product": meter.product, "meter": meter.name, "hourly": meter.rate,
                 "one_worker_30_days": _money(meter.rate * 720), "one_worker_730_hours": _money(meter.rate * 730)}
                for name, meter in rates.items()]
    detected = rates.get(platform or "")
    return {"status": "verified", "platform": platform, "workers": workers, "sku": sku["name"], "location": location,
            "rates": variants, "current_plan_30_days": _money(detected.rate * workers * 720) if detected and workers else None}


def verify_deployment(deployment: dict, today: date) -> dict:
    basis = deployment["estimate"]["quote"]["billing_basis"]
    subscription = deployment["subscription_id"]
    resource = deployment["resource_id"]
    start, through = date.fromisoformat(basis["from"]), date.fromisoformat(basis["through"])
    refresh_window = int(time.monotonic()) // 900
    app_service_plan = re.fullmatch(rf"/subscriptions/{re.escape(subscription)}/resourcegroups/[\w.()\-]+/providers/"
                                   r"microsoft\.web/serverfarms/[\w.()\-]+", resource, re.IGNORECASE | re.ASCII)
    billing = {"status": "unavailable", "meters": []}
    plan = {"status": "unavailable", "rates": []} if app_service_plan else None
    upstream_errors = (AzureIdentityError, httpx.HTTPError, ArithmeticError, ValueError, KeyError, TypeError, StopIteration)
    with ThreadPoolExecutor(max_workers=2) as pool:
        billed = pool.submit(_verify_billing, subscription, resource, start, through, refresh_window)
        configured = pool.submit(_verify_app_service_plan, subscription, resource, today, refresh_window) if app_service_plan else None
        try:
            billing = billed.result()
            if billing["total"] is not None:
                billing = {**billing, "change_since_forecast": billing["total"] - Decimal(str(basis["amount"]))}
        except upstream_errors:
            pass
        if configured:
            try:
                plan = configured.result()
            except upstream_errors:
                pass
    return {"billing": billing, "app_service": plan}
