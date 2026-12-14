"""Read Azure regions and VM sizes for the workspace subscription."""

import re
import time
from functools import lru_cache

import httpx

from backend.connectors.azure_identity import ARM, azure_token, safe_arm_next_link

REGION_PATTERN = r"^[a-z][a-z0-9]{0,39}$"
VM_SIZE_PATTERN = r"^Standard_[A-Za-z0-9_-]{1,71}$"
CATALOG_REFRESH_SECONDS = 1800


def _list_catalog(subscription_id: str, path: str, params: dict[str, str] | None) -> list[dict]:
    token = azure_token(subscription_id)
    url = f"{ARM}/subscriptions/{subscription_id}/{path}"
    items = []
    with httpx.Client(timeout=15, headers={"Authorization": f"Bearer {token}"}) as client:
        while url:
            response = client.get(url, params=params)
            response.raise_for_status()
            page = response.json()
            items.extend(page["value"])
            next_link = page.get("nextLink")
            url = safe_arm_next_link(next_link) if next_link else None
            params = None
    return items


@lru_cache(maxsize=8)
def _regions(subscription_id: str, refresh_window: int) -> list[dict]:
    locations = _list_catalog(subscription_id, "locations", {"api-version": "2022-12-01"})
    names = {location["name"]: location["displayName"] for location in locations
             if location.get("metadata", {}).get("regionType") == "Physical"
             and re.fullmatch(REGION_PATTERN, location["name"])}
    return [{"value": code, "label": label} for code, label in sorted(names.items(), key=lambda item: item[1].casefold())]


def _location_restricted(sku: dict, region: str) -> bool:
    for restriction in sku.get("restrictions", []):
        if restriction.get("type") == "Location":
            locations = restriction.get("restrictionInfo", {}).get("locations") or restriction.get("values", [])
            if not locations or region in {name.casefold() for name in locations}:
                return True
    return False


@lru_cache(maxsize=64)
def _sizes(subscription_id: str, region: str, refresh_window: int) -> list[dict]:
    skus = _list_catalog(subscription_id, "providers/Microsoft.Compute/skus", {
        "api-version": "2021-07-01", "$filter": f"location eq '{region}'",
    })
    options = {}
    for sku in skus:
        if sku.get("resourceType") != "virtualMachines" or region not in {name.casefold() for name in sku["locations"]}:
            continue
        name = sku["name"]
        if not re.fullmatch(VM_SIZE_PATTERN, name) or _location_restricted(sku, region):
            continue
        capabilities = {entry["name"]: entry["value"] for entry in sku.get("capabilities", [])}
        vcpus = capabilities.get("vCPUsAvailable") or capabilities.get("vCPUs")
        memory = capabilities.get("MemoryGB")
        features = [f"{vcpus} vCPU" if vcpus else None, f"{memory} GiB" if memory else None]
        label = " · ".join(part for part in [name, *features] if part)
        options[name] = label
    return [{"value": name, "label": options[name]} for name in sorted(options, key=str.casefold)]


def list_regions(subscription_id: str) -> list[dict]:
    return _regions(subscription_id, int(time.monotonic()) // CATALOG_REFRESH_SECONDS)


def list_sizes(subscription_id: str, region: str) -> list[dict]:
    return _sizes(subscription_id, region, int(time.monotonic()) // CATALOG_REFRESH_SECONDS)
