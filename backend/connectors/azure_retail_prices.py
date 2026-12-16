"""Look up Azure public pay-as-you-go meters and legacy Linux VM rates."""

import hashlib
import json
import re
import time
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from urllib.parse import urlsplit

import httpx

RETAIL_ENDPOINT = "https://prices.azure.com/api/retail/prices"
RETAIL_DOC = "https://learn.microsoft.com/rest/api/cost-management/retail-prices/azure-retail-prices"
MAX_METER_RESULTS = 200


@dataclass(frozen=True)
class RetailMeter:
    id: str
    service: str
    product: str
    sku: str
    name: str
    region: str
    unit: str
    rate: Decimal
    tier_minimum: Decimal
    effective_on: date | None = None


def _search_clause(term: str) -> str:
    quoted = "'" + term.replace("'", "''") + "'"
    matching_fields = ("serviceName", "productName", "meterName", "skuName", "armSkuName")
    return "(" + " or ".join(f"contains({field}, {quoted})" for field in matching_fields) + ")"


def _retail_meter(item: dict, region: str, today: date) -> RetailMeter | None:
    if item.get("type") != "Consumption" or item.get("currencyCode") != "USD":
        return None
    item_region = (item.get("armRegionName") or "global").lower()
    if region != item_region:
        return None
    try:
        start = date.fromisoformat(item["effectiveStartDate"][:10])
        end = date.fromisoformat(item["effectiveEndDate"][:10]) if item.get("effectiveEndDate") else None
        rate = Decimal(str(item["retailPrice"]))
        tier = Decimal(str(item.get("tierMinimumUnits", 0)))
        identity = (item["meterId"], item["productId"], item["skuId"], item_region, item["unitOfMeasure"], str(tier.normalize()))
        if not all(identity) or not rate.is_finite() or rate < 0 or not tier.is_finite() or tier < 0:
            return None
        if start > today or (end is not None and end <= today):
            return None
        meter_id = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        return RetailMeter(meter_id, item["serviceName"], item["productName"], item["skuName"], item["meterName"],
                           item_region, item["unitOfMeasure"], rate, tier, start)
    except (InvalidOperation, KeyError, ValueError, TypeError):
        return None


def _next_page(link: str) -> str:
    url = urlsplit(link)
    if url.scheme != "https" or url.netloc not in {"prices.azure.com", "prices.azure.com:443"} or url.path != "/api/retail/prices":
        raise ValueError("Azure returned an unexpected catalog page URL.")
    return link


@lru_cache(maxsize=128)
def _find_meters(region: str, term: str, today: date, refresh_window: int) -> tuple[tuple[RetailMeter, ...], bool]:
    location = "(armRegionName eq 'global' or armRegionName eq '')" if region == "global" else f"armRegionName eq '{region}'"
    params = {"$filter": f"priceType eq 'Consumption' and {location} and {_search_clause(term)}"}
    url = RETAIL_ENDPOINT
    rates = {}
    truncated = False
    with httpx.Client(timeout=12) as client:
        for page_index in range(2):
            response = client.get(url, params=params if page_index == 0 else None)
            if page_index and rates and response.status_code == 429:
                break
            response.raise_for_status()
            page = response.json()
            for item in page["Items"]:
                meter = _retail_meter(item, region, today)
                if meter and (meter.id not in rates or meter.effective_on > rates[meter.id].effective_on):
                    rates[meter.id] = meter
            continuation = page.get("NextPageLink")
            truncated = bool(continuation)
            if not continuation or len(rates) >= MAX_METER_RESULTS:
                break
            url = _next_page(continuation)
    meters = sorted(rates.values(), key=lambda meter: (
        meter.service.casefold(), meter.product.casefold(), meter.sku.casefold(), meter.name.casefold(), meter.tier_minimum,
    ))
    return tuple(meters[:MAX_METER_RESULTS]), truncated or len(meters) > MAX_METER_RESULTS


def find_meters(region: str, term: str, today: date) -> tuple[tuple[RetailMeter, ...], bool]:
    return _find_meters(region, term.strip(), today, int(time.monotonic()) // 1200)


@lru_cache(maxsize=128)
def _app_service_rates(region: str, sku: str, today: date, refresh_window: int) -> dict[str, RetailMeter]:
    # The catalog uses different ARM SKU aliases for Windows and Linux.
    matched = re.fullmatch(r"(p\d+m?)v(3)", sku.casefold())
    if not matched or not re.fullmatch(r"[a-z0-9]{1,40}", region):
        return {}
    display_sku = f"{matched[1].upper()} v{matched[2]}"
    params = {"$filter": f"serviceName eq 'Azure App Service' and armRegionName eq '{region}' "
                          f"and contains(meterName, '{display_sku}') and priceType eq 'Consumption'"}
    by_platform: dict[str, list[RetailMeter]] = {"Windows": [], "Linux": []}
    with httpx.Client(timeout=10) as client:
        url = RETAIL_ENDPOINT
        while url:
            response = client.get(url, params=params)
            response.raise_for_status()
            payload = response.json()
            for item in payload["Items"]:
                arm_sku = str(item.get("armSkuName", "")).casefold().split("_")
                platform = next((name for name in by_platform if name.casefold() in arm_sku), None)
                if (platform is None or not item.get("isPrimaryMeterRegion") or item.get("tierMinimumUnits") != 0
                        or item.get("unitOfMeasure") != "1 Hour" or item.get("skuName", "").casefold().replace(" ", "") != sku.casefold()):
                    continue
                meter = _retail_meter(item, region, today)
                if meter:
                    by_platform[platform].append(meter)
            continuation = payload.get("NextPageLink")
            url = _next_page(continuation) if continuation else ""
            params = None
    rates = {}
    for platform, meters in by_platform.items():
        newest = max((meter.effective_on for meter in meters), default=None)
        current = [meter for meter in meters if meter.effective_on == newest]
        if len({meter.rate for meter in current}) == 1:
            rates[platform] = current[0]
    return rates


def app_service_rates(region: str, sku: str, today: date) -> dict[str, RetailMeter]:
    return _app_service_rates(region, sku, today, int(time.monotonic()) // 1200)


@dataclass(frozen=True)
class VmRate:
    hourly: Decimal
    meter: str
    meter_id: str | None
    rate_effective_from: date | None


def lookup_linux_vm_rate(sku: str, region: str, today: date) -> VmRate:
    filters = (
        f"serviceName eq 'Virtual Machines' and armRegionName eq '{region}' "
        f"and armSkuName eq '{sku}' and priceType eq 'Consumption'"
    )
    response = httpx.get(RETAIL_ENDPOINT, params={"$filter": filters}, timeout=7)
    response.raise_for_status()
    catalog = response.json()
    if catalog.get("NextPageLink"):
        raise ValueError("The price lookup returned too many meters to identify a single compute rate.")
    rates_by_meter = {}
    for item in catalog["Items"]:
        if not (
            item.get("type") == "Consumption" and item.get("currencyCode") == "USD"
            and item.get("serviceName") == "Virtual Machines" and item.get("armSkuName") == sku
            and item.get("armRegionName") == region and item.get("unitOfMeasure") == "1 Hour"
            and item.get("isPrimaryMeterRegion") is True and item.get("tierMinimumUnits") == 0
        ):
            continue
        product = item.get("productName", "")
        billing_label = f'{item.get("meterName", "")} {item.get("skuName", "")}'.lower()
        if not product.startswith("Virtual Machines ") or not product.endswith(" Series"):
            continue
        if "spot" in billing_label or "low priority" in billing_label:
            continue
        try:
            effective = date.fromisoformat(item["effectiveStartDate"][:10])
            rate = Decimal(str(item["retailPrice"]))
        except (KeyError, ValueError, TypeError, InvalidOperation):
            continue
        meter_id = item.get("meterId")
        if not meter_id or effective > today or not rate.is_finite() or rate <= 0:
            continue
        previous = rates_by_meter.get(meter_id)
        if previous is None or effective > previous.rate_effective_from:
            rates_by_meter[meter_id] = VmRate(rate, item["meterName"], meter_id, effective)

    if len(rates_by_meter) != 1:
        raise ValueError("Azure did not return a single Linux pay-as-you-go compute meter for this region and size.")
    return next(iter(rates_by_meter.values()))
