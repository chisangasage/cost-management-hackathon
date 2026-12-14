"""Discover new Azure Storage accounts and cost-relevant Container Apps changes."""

import hashlib
from datetime import datetime, timezone


PILOT_SERVICES = {
    "microsoft.storage/storageaccounts": "Storage",
    "microsoft.app/containerapps": "Azure Container Apps",
}

CHANGE_QUERY = """
resourcechanges
| extend target = tolower(tostring(properties.targetResourceId)), resourceType = tostring(properties.targetResourceType),
         changeType = tostring(properties.changeType), changedAt = tostring(properties.changeAttributes.timestamp)
| where resourceType in~ ('microsoft.storage/storageaccounts', 'microsoft.app/containerapps')
| where changeType in~ ('Create', 'Update')
| project id, target, changeType, changedAt, changedPaths = bag_keys(properties.changes)
| join kind=inner (
    Resources
    | where type in~ ('microsoft.storage/storageaccounts', 'microsoft.app/containerapps')
    | project target = tolower(id), resourceName = name, resourceType = type, resourceGroup, location, shape = tostring(sku.name)
) on target
| project id, target, changeType, changedAt, changedPaths, resourceName, resourceType, resourceGroup, location, shape
| order by id asc
"""


def _cost_paths(kind: str, paths: list[str]) -> list[str]:
    if kind == "microsoft.storage/storageaccounts":
        return [path for path in paths if path.casefold().startswith(("sku", "kind", "properties.accesstier"))]
    return [path for path in paths if any(part in path.casefold() for part in (
        ".resources", ".scale", "workloadprofilename", "activerevisionsmode",
    ))]


def parse_deployment_changes(rows: list[dict], subscription_id: str, subscription: str) -> list[dict]:
    changes = []
    for row in rows:
        kind = row["resourceType"].casefold()
        target = row["target"].casefold()
        if kind not in PILOT_SERVICES or not target.startswith(f"/subscriptions/{subscription_id}/"):
            continue
        changed_at = datetime.fromisoformat(row["changedAt"]).astimezone(timezone.utc)
        paths = _cost_paths(kind, row.get("changedPaths") or [])
        if row["changeType"].casefold() != "create" and not paths:
            continue
        region = row["location"].casefold()
        if not region:
            continue
        changes.append({
            "id": hashlib.sha256(row["id"].casefold().encode()).hexdigest(), "resource_id": target,
            "subscription_id": subscription_id, "subscription": subscription, "resource_group": row["resourceGroup"],
            "resource": row["resourceName"], "service": PILOT_SERVICES[kind], "region": region,
            "sku": row.get("shape") or None, "change_type": row["changeType"].capitalize(),
            "changed_at": changed_at.isoformat(), "changed_on": changed_at.date().isoformat(),
            "changed_paths": paths,
        })
    return changes
