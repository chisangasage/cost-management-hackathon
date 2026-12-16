"""Discover new Azure resources and configuration changes across resource types."""

import hashlib
from datetime import datetime, timezone


SERVICE_NAMES = {
    "microsoft.storage/storageaccounts": "Storage",
    "microsoft.app/containerapps": "Azure Container Apps",
    "microsoft.compute/virtualmachines": "Virtual Machines",
    "microsoft.compute/virtualmachinescalesets": "Virtual Machine Scale Sets",
    "microsoft.compute/disks": "Managed Disks",
    "microsoft.compute/snapshots": "Snapshots",
    "microsoft.web/sites": "App Service",
    "microsoft.web/serverfarms": "App Service",
    "microsoft.web/certificates": "App Service Certificates",
    "microsoft.sql/servers/databases": "SQL Database",
    "microsoft.dbforpostgresql/flexibleservers": "Azure Database for PostgreSQL",
    "microsoft.keyvault/vaults": "Key Vault",
    "microsoft.containerservice/managedclusters": "Azure Kubernetes Service",
    "microsoft.cognitiveservices/accounts": "Azure AI Services",
    "microsoft.search/searchservices": "Azure AI Search",
    "microsoft.insights/components": "Application Insights",
    "microsoft.operationalinsights/workspaces": "Log Analytics",
    "microsoft.logic/workflows": "Logic Apps",
    "microsoft.network/publicipaddresses": "IP Addresses",
    "microsoft.network/loadbalancers": "Load Balancer",
    "microsoft.network/virtualnetworks": "Virtual Network",
}

NON_CONFIGURATION_PATHS = ("tags", "systemdata", "etag", "properties.provisioningstate")

CHANGE_QUERY = """
resourcechanges
| extend targetId = tostring(properties.targetResourceId), resourceType = tostring(properties.targetResourceType),
         changeType = tostring(properties.changeType), changedAt = tostring(properties.changeAttributes.timestamp)
| where changeType in~ ('Create', 'Update') and isnotempty(targetId) and isnotempty(resourceType)
| project id, targetId, target = tolower(targetId), resourceType, changeType, changedAt, changedPaths = bag_keys(properties.changes)
| join kind=leftouter (
    Resources
    | project target = tolower(id), resourceName = name, resourceKind = kind, resourceGroup, location,
              shape = coalesce(tostring(sku.name), tostring(properties.hardwareProfile.vmSize), tostring(sku.tier))
) on target
| project id, targetId, target, changeType, changedAt, changedPaths, resourceName, resourceType, resourceKind, resourceGroup, location, shape
| order by id asc
"""


def _configuration_paths(kind: str, paths: list[str]) -> list[str]:
    paths = [path for path in paths if not any(path.casefold() == field or path.casefold().startswith(f"{field}.")
                                               for field in NON_CONFIGURATION_PATHS)]
    if kind == "microsoft.storage/storageaccounts":
        return [path for path in paths if path.casefold().startswith(("sku", "kind", "properties.accesstier"))]
    if kind == "microsoft.app/containerapps":
        return [path for path in paths if any(part in path.casefold() for part in (
            ".resources", ".scale", "workloadprofilename", "activerevisionsmode",
        ))]
    return paths


def parse_deployment_changes(rows: list[dict], subscription_id: str, subscription: str) -> list[dict]:
    prefix = f"/subscriptions/{subscription_id.casefold()}/"
    changes = []
    for row in rows:
        kind = (row.get("resourceType") or "").casefold()
        resource_id = row.get("targetId") or row.get("target") or ""
        target = resource_id.casefold()
        change_type = (row.get("changeType") or "").capitalize()
        event_id = row.get("id")
        if not kind or not event_id or not target.startswith(prefix) or change_type not in {"Create", "Update"}:
            continue
        try:
            changed_at = datetime.fromisoformat(row.get("changedAt") or "")
        except ValueError:
            continue
        if changed_at.tzinfo is None:
            continue
        changed_at = changed_at.astimezone(timezone.utc)
        paths = _configuration_paths(kind, row.get("changedPaths") or [])
        if change_type == "Update" and not paths:
            continue
        relative_path = resource_id[len(prefix):].split("/")
        group = row.get("resourceGroup") or ""
        if not group and len(relative_path) > 1 and relative_path[0].casefold() == "resourcegroups":
            group = relative_path[1]
        service = SERVICE_NAMES.get(kind, kind)
        if kind == "microsoft.web/sites" and "functionapp" in (row.get("resourceKind") or "").casefold().split(","):
            service = "Azure Functions"
        changes.append({
            "id": hashlib.sha256(event_id.casefold().encode()).hexdigest(), "resource_id": target,
            "subscription_id": subscription_id, "subscription": subscription, "resource_group": group,
            "resource": row.get("resourceName") or relative_path[-1], "resource_type": kind,
            "service": service, "region": (row.get("location") or "").casefold() or None,
            "sku": row.get("shape") or None, "change_type": change_type,
            "changed_at": changed_at.isoformat(), "changed_on": changed_at.date().isoformat(),
            "changed_paths": paths,
        })
    return changes
