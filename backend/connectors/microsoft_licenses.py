"""Read commercial licence entitlements from Microsoft Graph."""

from datetime import datetime, timezone
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

import httpx

from backend.connectors.azure_identity import GRAPH, AzureIdentityError, graph_token

SKU_PATH = "/v1.0/subscribedSkus"
SKU_FIELDS = "id,skuPartNumber,prepaidUnits,consumedUnits,capabilityStatus"
CACHE_SECONDS = 900
RETRY_SECONDS = 60
LICENSE_NAMES = {
    "ADV_COMMS": "Microsoft Teams Advanced Communications",
    "FLOW_FREE": "Power Automate Free",
    "MCOEV": "Microsoft Teams Phone Standard",
    "MCOPSTN2": "Microsoft Teams Domestic and International Calling Plan",
    "Microsoft_365_ Business_ Premium_(no Teams)": "Microsoft 365 Business Premium (no Teams)",
    "Microsoft_365_Copilot": "Microsoft 365 Copilot",
    "Microsoft_Entra_Suite": "Microsoft Entra Suite",
    "Microsoft_Intune_Suite": "Microsoft Intune Suite",
    "Microsoft_Teams_Enterprise_New": "Microsoft Teams Enterprise",
    "O365_BUSINESS_ESSENTIALS": "Microsoft 365 Business Basic",
    "O365_BUSINESS_PREMIUM": "Microsoft 365 Business Standard",
    "SPB": "Microsoft 365 Business Premium",
    "SPE_E3": "Microsoft 365 E3",
    "SPE_E5": "Microsoft 365 E5",
    "POWER_BI_STANDARD": "Power BI Free",
    "POWER_BI_PRO": "Power BI Pro",
    "PBI_PREMIUM_PER_USER": "Power BI Premium Per User",
    "POWERAPPS_DEV": "Power Apps Developer Plan",
    "POWERAPPS_PER_USER": "Power Apps Premium",
    "PROJECTPREMIUM": "Planner and Project Plan 5",
    "VISIOCLIENT": "Visio Plan 2",
    "AAD_PREMIUM": "Microsoft Entra ID P1",
    "AAD_PREMIUM_P2": "Microsoft Entra ID P2",
}


def read_licenses(client: httpx.Client, token: str) -> list[dict]:
    url = f"{GRAPH}{SKU_PATH}"
    params = {"$select": SKU_FIELDS}
    visited = set()
    rows = []
    while url:
        target = urlsplit(url)
        if target.scheme != "https" or target.netloc != "graph.microsoft.com" or target.path != SKU_PATH or url in visited:
            raise ValueError("Microsoft Graph returned an invalid licence page.")
        visited.add(url)
        response = client.get(url, params=params, headers={"Authorization": f"Bearer {token}"})
        response.raise_for_status()
        page = response.json()
        for record in page["value"]:
            sku = record["skuPartNumber"]
            enabled = int(record["prepaidUnits"]["enabled"])
            assigned = int(record["consumedUnits"])
            if enabled < 0 or assigned < 0:
                raise ValueError("Microsoft Graph returned an invalid licence count.")
            rows.append({"id": record["id"], "sku": sku, "name": LICENSE_NAMES.get(sku, sku),
                         "enabled": enabled, "assigned": assigned, "status": record["capabilityStatus"]})
        url = page.get("@odata.nextLink")
        params = None
    return sorted(rows, key=lambda row: (row["name"].casefold(), row["id"]))


class LicenseCache:
    def __init__(self):
        self._lock = Lock()
        self._snapshot = {"status": "unavailable", "as_of": None, "rows": []}
        self._refresh_at = 0.0

    def get(self) -> dict:
        with self._lock:
            if monotonic() < self._refresh_at:
                return self._snapshot
            failure = None
            try:
                token = graph_token()
                with httpx.Client(timeout=12) as client:
                    rows = read_licenses(client, token)
            except httpx.HTTPStatusError as exc:
                failure = "access_denied" if exc.response.status_code in (401, 403) else "unavailable"
            except (AzureIdentityError, httpx.HTTPError, AttributeError, KeyError, TypeError, ValueError):
                failure = "unavailable"
            if failure:
                self._snapshot = {**self._snapshot, "status": "cached" if self._snapshot["as_of"] else failure}
                self._refresh_at = monotonic() + RETRY_SECONDS
            else:
                self._snapshot = {"status": "current", "as_of": datetime.now(timezone.utc).isoformat(), "rows": rows}
                self._refresh_at = monotonic() + CACHE_SECONDS
            return self._snapshot


license_cache = LicenseCache()
