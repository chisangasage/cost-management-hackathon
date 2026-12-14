"""Estimate 30 days of Azure charges from detected resource configuration and metrics."""

import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

import httpx

from backend.connectors.azure_identity import ARM, AzureIdentityError, azure_token
from backend.connectors.azure_retail_prices import RetailMeter, find_meters
from backend.connectors.microsoft_billing_docs import search_deployment_billing
from backend.deployment_estimates import MeterCharge, SAMPLE_METERS, quote_meter_charges

GIB = Decimal(1024) ** 3
SECONDS_30_DAYS = Decimal(30 * 24 * 60 * 60)
RESOURCE_TYPES = {"Storage": ("microsoft.storage/storageaccounts", "2024-01-01"),
                  "Azure Container Apps": ("microsoft.app/containerapps", "2025-01-01")}
REDUNDANCY_NAMES = {"LRS": "LRS", "ZRS": "ZRS", "GRS": "GRS", "RAGRS": "RA-GRS", "GZRS": "GZRS", "RAGZRS": "RA-GZRS"}
READ_OPERATIONS = {"getblob"}
WRITE_OPERATIONS = {"putblob", "putblock", "putblocklist", "putpage", "appendblock", "copyblob", "setblobmetadata", "setblobproperties"}


class AutomaticEstimateError(RuntimeError):
    """An estimation issue suitable for the watchlist."""


def _decimal(value) -> Decimal:
    amount = Decimal(str(value))
    if not amount.is_finite() or amount < 0:
        raise ValueError("Expected a finite nonnegative quantity")
    return amount


def _read_metrics(client: httpx.Client, path: str, namespace: str, name: str, aggregate: str,
                  today: date, *, by_api: bool = False) -> list[tuple[str, str, Decimal]]:
    params = {"api-version": "2023-10-01", "metricnamespace": namespace, "metricnames": name,
              "timespan": f"{today - timedelta(days=7)}T00:00:00Z/{today}T00:00:00Z",
              "interval": "P1D", "aggregation": aggregate, "AutoAdjustTimegrain": "true"}
    if by_api:
        params["$filter"] = "ApiName eq '*'"
        params["top"] = "100"
    try:
        response = client.get(f"{ARM}{path}/providers/Microsoft.Insights/metrics", params=params)
        response.raise_for_status()
        points = []
        for metric in response.json().get("value", []):
            if metric.get("name", {}).get("value", "").casefold() != name.casefold():
                continue
            for series in metric.get("timeseries", []):
                api = next((value["value"].casefold() for value in series.get("metadatavalues", [])
                            if value.get("name", {}).get("value", "").casefold() == "apiname"), "")
                for point in series.get("data", []):
                    amount = point.get(aggregate.lower())
                    timestamp = point["timeStamp"]
                    if amount is not None and timestamp[:10] < today.isoformat():
                        points.append((api, timestamp, _decimal(amount)))
        return points
    except (httpx.HTTPError, KeyError, TypeError, ValueError, InvalidOperation):
        return []


def _monthly_count(points: list[tuple[str, str, Decimal]]) -> Decimal | None:
    days = {timestamp[:10] for _, timestamp, _ in points}
    return sum(value for _, _, value in points) * Decimal(30) / len(days) if days else None


def _meter(rates: list[RetailMeter]) -> RetailMeter | None:
    if not rates or len({(item.unit, item.rate) for item in rates}) != 1:
        return None
    return min(rates, key=lambda item: item.id)


def _storage_capacity_lines(meters: list[RetailMeter], capacity: Decimal, source: str) -> list[MeterCharge]:
    tiers = sorted({meter.tier_minimum for meter in meters})
    if not tiers or tiers[0] != 0:
        raise AutomaticEstimateError("Microsoft's catalog did not return the matching Blob Storage capacity price.")
    lines = []
    for i, start in enumerate(tiers):
        price = _meter([meter for meter in meters if meter.tier_minimum == start])
        if price is None:
            raise AutomaticEstimateError("Azure returned conflicting capacity rates for this Storage account.")
        stop = tiers[i + 1] if i + 1 < len(tiers) else capacity
        quantity = max(Decimal(0), min(capacity, stop) - start)
        if quantity or (capacity == 0 and start == 0):
            lines.append(MeterCharge(price, quantity, usage_source=source))
    return lines


def _storage_quote(client: httpx.Client, path: str, resource: dict, region: str, today: date):
    sku = resource.get("sku", {}).get("name", "")
    kind = resource.get("kind", "").casefold()
    properties = resource.get("properties", {})
    tier = properties.get("accessTier", "")
    redundancy = REDUNDANCY_NAMES.get(sku.removeprefix("Standard_")) if sku.startswith("Standard_") else None
    if kind not in {"storagev2", "blobstorage"} or not redundancy or tier not in {"Hot", "Cool", "Cold"}:
        raise AutomaticEstimateError("This Storage account needs a manual quote for its kind, SKU or access tier.")
    product = "General Block Blob v2" if kind == "storagev2" else "Blob Storage"
    if properties.get("isHnsEnabled"):
        product += " Hierarchical Namespace"
    term = f"{tier} {redundancy}"
    rates, _ = find_meters(region, term, today)
    prices = [meter for meter in rates if meter.service == "Storage" and meter.product == product]
    capacity_rates = [meter for meter in prices if meter.name == f"{term} Data Stored" and meter.unit == "1 GB/Month"]

    namespace = "Microsoft.Storage/storageAccounts/blobServices"
    blob_path = path + "/blobServices/default"
    capacity_points = _read_metrics(client, blob_path, namespace, "BlobCapacity", "Average", today)
    latest = max(capacity_points, key=lambda point: point[1], default=None)
    capacity = latest[2] / GIB if latest else Decimal(10)
    capacity_source = f"Azure Monitor · {latest[1][:10]} capacity held constant" if latest else "Planning assumption · 10 GiB stored"
    lines = _storage_capacity_lines(capacity_rates, capacity, capacity_source)

    transactions = _read_metrics(client, blob_path, namespace, "Transactions", "Total", today, by_api=True)
    missing = []
    for name, apis, assumed in (("Read", READ_OPERATIONS, Decimal(10000)), ("Write", WRITE_OPERATIONS, Decimal(2000))):
        usage = _monthly_count([point for point in transactions if point[0] in apis])
        rate = _meter([meter for meter in prices if meter.sku == term and meter.name.startswith(f"{tier} ")
                       and meter.name.endswith(f" {name} Operations")
                       and meter.tier_minimum == 0 and meter.unit == "10K"])
        if rate is None:
            missing.append(f"{name.lower()} operations")
            continue
        source = "Azure Monitor · observed API activity projected over 30 days" if usage is not None else f"Planning assumption · {assumed:,} {name.lower()} operations"
        lines.append(MeterCharge(rate, (usage if usage is not None else assumed) / Decimal(10000), usage_source=source))

    notes = [f"Models Blob capacity at the account's {tier} default tier. Storage in other tiers, network transfer, retrieval, and other transactions are outside this estimate."]
    if missing:
        notes.append(f"The catalog did not supply a matching rate for {' and '.join(missing)} in this estimate.")
    return lines, " / ".join((sku, tier, region)), notes, f"Azure {product} {tier} {redundancy} capacity GB per month and read write operation billing"


def _container_quote(client: httpx.Client, path: str, resource: dict, region: str, today: date):
    properties = resource["properties"]
    if str(properties.get("workloadProfileName") or "Consumption").casefold() != "consumption":
        raise AutomaticEstimateError("Select pricing meters manually for this Container Apps workload profile.")
    template = properties["template"]
    resources = [container["resources"] for container in template["containers"]]
    if any(not str(item.get("memory", "")).endswith("Gi") for item in resources):
        raise AutomaticEstimateError("Azure did not return a recognized Container Apps CPU and memory configuration.")
    cpu = sum(_decimal(item["cpu"]) for item in resources)
    memory = sum(_decimal(item["memory"].removesuffix("Gi")) for item in resources)

    rates, _ = find_meters(region, "Container Apps", today)
    prices = [meter for meter in rates if meter.service == "Azure Container Apps" and meter.tier_minimum == 0
              and not any(word in f"{meter.product} {meter.sku}".casefold() for word in ("flex", "dedicated"))]
    cpu_price = _meter([meter for meter in prices if "active" in meter.name.casefold() and "vcpu" in meter.name.casefold()
                        and meter.unit in {"1 Second", "1 vCPU Second"}])
    memory_price = _meter([meter for meter in prices if "active" in meter.name.casefold() and "memory" in meter.name.casefold()
                           and meter.unit in {"1 Second", "1 GiB Second"}])
    if not cpu_price or not memory_price:
        raise AutomaticEstimateError("Azure did not return a unique active CPU and memory price for this Container Apps region.")

    observed = _read_metrics(client, path, "Microsoft.App/containerApps", "Replicas", "Average", today)
    if observed and properties.get("configuration", {}).get("activeRevisionsMode") != "Multiple":
        replicas = sum(point[2] for point in observed) / len(observed)
        source = "Azure Monitor · observed replica count projected at active rates"
    else:
        replicas = _decimal(max(1, template.get("scale", {}).get("minReplicas") or 0))
        source = f"Planning assumption · {replicas} continuously active replica(s)"

    lines = [MeterCharge(cpu_price, cpu * replicas * SECONDS_30_DAYS, usage_source=source),
             MeterCharge(memory_price, memory * replicas * SECONDS_30_DAYS, usage_source=source)]
    request_count = _monthly_count(_read_metrics(client, path, "Microsoft.App/containerApps", "Requests", "Total", today))
    request_rate = _meter([meter for meter in prices if "request" in meter.name.casefold() and meter.unit == "1M"])
    if request_rate and request_rate.rate > 0 and request_count is not None:
        lines.append(MeterCharge(request_rate, request_count / Decimal(1000000), usage_source="Azure Monitor · observed requests projected over 30 days"))
    notes = ["Uses configured container CPU and memory at active consumption rates. Subscription free grants, idle rates, network charges and shared environment services are outside this estimate."]
    if len(lines) < 3:
        notes.append("HTTP request charges need a usage count and matching paid catalog meter.")
    return lines, f"Consumption / {cpu} vCPU / {memory} GiB / {region}", notes, "Azure Container Apps Consumption plan active billing vCPU seconds GiB seconds requests free grant"


def automatic_deployment_quote(deployment: dict, today: date, budget: dict | None, *, demo: bool) -> dict:
    service = deployment["service"]
    if service not in RESOURCE_TYPES:
        raise AutomaticEstimateError("This deployment type needs a manual price estimate.")
    try:
        if demo:
            meter_id = "sample-blob-storage" if service == "Storage" else "sample-container-cpu"
            meter = next(meter for meter in SAMPLE_METERS if meter.id == meter_id)
            charges = [MeterCharge(meter, Decimal(250 if service == "Storage" else 1000000), usage_source="Sample usage")]
            config, notes = "Sample deployment", ["Uses sample usage and rates."]
            evidence = {"status": "sample", "source_urls": []}
        else:
            kind, version = RESOURCE_TYPES[service]
            sub = deployment["subscription_id"]
            path = deployment["resource_id"]
            pattern = rf"/subscriptions/{re.escape(sub)}/resourcegroups/[a-z0-9_.()\-]+/providers/{kind}/[a-z0-9_.()\-]+"
            if not re.fullmatch(pattern, path, re.IGNORECASE):
                raise AutomaticEstimateError("The detected Azure resource ID is outside this deployment's scope.")
            with httpx.Client(timeout=12, headers={"Authorization": f"Bearer {azure_token(sub)}"}) as client:
                response = client.get(ARM + path, params={"api-version": version})
                response.raise_for_status()
                resource = response.json()
                region = resource["location"].lower()
                if not re.fullmatch(r"[a-z][a-z0-9]{0,39}", region):
                    raise AutomaticEstimateError("Azure did not return a region supported by the pricing catalog.")
                calculate = _storage_quote if service == "Storage" else _container_quote
                charges, config, notes, query = calculate(client, path, resource, region, today)
            evidence = search_deployment_billing(query)
    except AzureIdentityError as exc:
        raise AutomaticEstimateError("The Azure service principal could not authenticate to read this deployment.") from exc
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        if code == 429:
            raise AutomaticEstimateError("Azure rate-limited this estimate. Retry the price lookup shortly.") from None
        raise AutomaticEstimateError(f"Azure could not provide the deployment configuration or rates (HTTP {code}).") from None
    except (httpx.HTTPError, KeyError, ValueError, TypeError, InvalidOperation):
        raise AutomaticEstimateError("ZigOS could not verify this deployment's configuration or Azure prices.") from None
    return {**quote_meter_charges(charges, today, budget, demo=demo, evidence=evidence),
            "configuration": config, "assumptions": notes,
            "usage_is_assumed": any((line.usage_source or "").startswith("Planning assumption") for line in charges)}
