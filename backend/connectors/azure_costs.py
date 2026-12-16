"""Read-only Azure Cost Management Query and Resource Graph collection.

Cost Query returns aggregated pre-tax usage, not invoice line items. The importer
keeps those records under their own source keys for later reconciliation.
"""

import hashlib
import time
from datetime import date, datetime, time as clock_time, timedelta, timezone
from decimal import Decimal
from uuid import UUID

import httpx

from backend.connectors.azure_identity import ARM, azure_account, azure_token, safe_arm_next_link
from backend.connectors.base import CostConnector
from backend.models import Provider, Resource, ScopedBudget, Subscription, utcnow
from backend.schemas import ChargeInput

COST_API_VERSION = "2026-06-01"
GRAPH_API_VERSION = "2024-04-01"


class AzureCostConnector(CostConnector):
    def __init__(self, subscription_id: str, client: httpx.Client | None = None, token_getter=None):
        self.subscription_id = str(UUID(subscription_id))
        self.client = client or httpx.Client(timeout=60)
        self.token_getter = token_getter or azure_token

    def health_check(self) -> bool:
        return bool(azure_account(self.subscription_id))

    def _post(self, url: str, body: dict, token: str, *, retry_after_limit: int = 12) -> dict:
        for attempt in range(3):
            try:
                response = self.client.post(url, json=body, headers={"Authorization": f"Bearer {token}"})
            except httpx.TransportError:
                if attempt == 2:
                    raise
                time.sleep(2 ** attempt)
                continue
            if response.status_code in {429, 500, 502, 503, 504} and attempt < 2:
                delay = max((int(value) for name, value in response.headers.items()
                             if name.endswith("retry-after") and value.isdecimal()), default=2 ** attempt)
                if delay <= retry_after_limit:
                    time.sleep(max(delay, 1))
                    continue
            response.raise_for_status()
            return response.json() if response.content else {}
        raise RuntimeError("Azure request retry limit reached")

    def fetch(self, start: date, end: date) -> list[dict]:
        return self._fetch_cost_pages(start, end, ("ResourceId",), "Usage")

    def fetch_group_costs(self, start: date, end: date, *, retry_after_limit: int = 12) -> list[dict]:
        return self._fetch_cost_pages(start, end, ("ResourceGroupName",), "ActualCost", retry_after_limit=retry_after_limit)

    def fetch_billing_costs(self, start: date, end: date) -> list[dict]:
        return self._fetch_cost_pages(start, end, ("ResourceGroupName", "ResourceId"), "ActualCost", retry_after_limit=65)

    def fetch_resource_meter_costs(self, start: date, end: date, resource_id: str, *, include_quantity: bool) -> list[dict]:
        if not resource_id.casefold().startswith(f"/subscriptions/{self.subscription_id}/"):
            raise ValueError("The resource ID does not belong to this subscription.")
        return self._fetch_cost_pages(start, end, ("Meter", "Product"), "ActualCost", retry_after_limit=2,
                                      resource_id=resource_id, include_quantity=include_quantity)

    def _fetch_cost_pages(self, start: date, end: date, dimensions: tuple[str, ...], cost_type: str,
                          *, retry_after_limit: int = 12, resource_id: str | None = None,
                          include_quantity: bool = False) -> list[dict]:
        if end <= start:
            raise ValueError("end must be after start")
        token = self.token_getter(self.subscription_id)
        body = {
            "type": cost_type,
            "timeframe": "Custom",
            "timePeriod": {
                "from": datetime.combine(start, clock_time(), timezone.utc).isoformat().replace("+00:00", "Z"),
                "to": datetime.combine(end, clock_time(), timezone.utc).isoformat().replace("+00:00", "Z"),
            },
            "dataset": {
                "granularity": "Daily",
                "aggregation": {"totalCost": {"name": "PreTaxCost", "function": "Sum"}},
                "grouping": [{"type": "Dimension", "name": dimension} for dimension in dimensions],
            },
        }
        if resource_id:
            body["dataset"]["filter"] = {"dimensions": {"name": "ResourceId", "operator": "In", "values": [resource_id]}}
        if include_quantity:
            body["dataset"]["aggregation"]["totalUsage"] = {"name": "UsageQuantity", "function": "Sum"}
        url = f"{ARM}/subscriptions/{self.subscription_id}/providers/Microsoft.CostManagement/query?api-version={COST_API_VERSION}"
        pages = []
        visited = set()
        while url:
            if url in visited:
                raise ValueError("Azure returned a repeated billing page.")
            visited.add(url)
            page = self._post(url, body, token, retry_after_limit=retry_after_limit)
            pages.append(page)
            next_link = page.get("properties", {}).get("nextLink")
            url = safe_arm_next_link(next_link) if next_link else ""
        return pages

    def normalize(self, pages: list[dict]) -> list[ChargeInput]:
        records = []
        for page in pages:
            properties = page.get("properties", {})
            columns = {column["name"].lower(): i for i, column in enumerate(properties.get("columns", []))}
            amount_index = next((columns[name] for name in ("totalcost", "pretaxcost", "costinbillingcurrency") if name in columns), None)
            date_index = columns.get("usagedate")
            currency_index = columns.get("currency", columns.get("billingcurrencycode"))
            resource_index = columns.get("resourceid")
            if properties.get("rows") and (amount_index is None or date_index is None or currency_index is None):
                raise ValueError(f"Azure cost query missing required columns: {sorted(columns)}")
            for row in properties.get("rows", []):
                raw_date = str(row[date_index])
                usage_date = datetime.strptime(raw_date, "%Y%m%d").date() if raw_date.isdigit() else date.fromisoformat(raw_date[:10])
                resource = str(row[resource_index] or "").lower() if resource_index is not None else ""
                resource = resource if resource.startswith(f"/subscriptions/{self.subscription_id}/") else ""
                currency = str(row[currency_index]).upper()
                identity = f"{self.subscription_id}:{usage_date}:{resource}:{currency}:actual"
                source_key = "azure-query:" + hashlib.sha256(identity.encode()).hexdigest()
                records.append(ChargeInput(
                    provider="Azure", subscription_external_id=self.subscription_id,
                    source_key=source_key, usage_date=usage_date, amount=Decimal(str(row[amount_index])),
                    currency=currency, charge_type="usage", resource_external_id=resource or None,
                ))
        return records

    def fetch_inventory(self) -> list[dict]:
        return self._resource_graph("Resources | project id, name, type, resourceGroup, subscriptionId, location, tags | order by id asc")

    def fetch_resource_groups(self) -> list[dict]:
        return self._resource_graph(
            "ResourceContainers | where type =~ 'microsoft.resources/subscriptions/resourcegroups' "
            "| project id, name | order by id asc"
        )

    def _resource_graph(self, query: str) -> list[dict]:
        token = self.token_getter(self.subscription_id)
        url = f"{ARM}/providers/Microsoft.ResourceGraph/resources?api-version={GRAPH_API_VERSION}"
        body = {
            "subscriptions": [self.subscription_id],
            "query": query,
            "options": {"resultFormat": "objectArray", "$top": 1000},
        }
        rows = []
        while True:
            page = self._post(url, body, token)
            rows.extend(page.get("data", []))
            cursor = page.get("$skipToken")
            if not cursor:
                return rows
            body["options"]["$skipToken"] = cursor

    def fetch_budgets(self) -> list[dict]:
        token = self.token_getter(self.subscription_id)
        url = f"{ARM}/subscriptions/{self.subscription_id}/providers/Microsoft.Consumption/budgets?api-version=2024-08-01"
        rows = []
        while url:
            response = self.client.get(url, headers={"Authorization": f"Bearer {token}"})
            response.raise_for_status()
            page = response.json()
            rows.extend(page.get("value", []))
            next_link = page.get("nextLink")
            url = safe_arm_next_link(next_link) if next_link else ""
        return rows


def upsert_inventory(db, subscription_id: str, subscription_name: str, rows: list[dict]) -> int:
    from sqlalchemy import select

    provider = db.scalar(select(Provider).where(Provider.name == "Azure"))
    if provider is None:
        provider = Provider(name="Azure")
        db.add(provider)
        db.flush()
    account_id = subscription_id.lower()
    account = db.scalar(select(Subscription).where(Subscription.provider_id == provider.id, Subscription.external_account_id == account_id))
    if account is None:
        account = Subscription(provider_id=provider.id, external_account_id=account_id, name=subscription_name, currency="USD", synthetic=False)
        db.add(account)
        db.flush()
    else:
        account.name = subscription_name
    existing = {resource.external_id: resource for resource in db.scalars(select(Resource).where(Resource.provider_id == provider.id, Resource.subscription_id == account.id))}
    count = 0
    for row in rows:
        external_id = str(row.get("id") or "").lower()
        if not external_id.startswith(f"/subscriptions/{account_id}/"):
            continue
        tags = {str(key).lower(): str(value) for key, value in (row.get("tags") or {}).items() if value is not None}
        resource = existing.get(external_id)
        if resource is None:
            resource = Resource(provider_id=provider.id, subscription_id=account.id, external_id=external_id, name=str(row.get("name") or external_id.rsplit("/", 1)[-1])[:512], kind=str(row.get("type") or "unknown")[:80], status="active", synthetic=False)
            db.add(resource)
            existing[external_id] = resource
        resource.name = str(row.get("name") or resource.name)[:512]
        resource.kind = str(row.get("type") or resource.kind)[:80]
        if row.get("location"):
            resource.location = str(row["location"]).strip().casefold()[:100]
        resource.project = tags.get("project") or tags.get("application")
        resource.client = tags.get("client") or tags.get("customer")
        resource.department = tags.get("department") or tags.get("costcenter") or tags.get("cost-centre")
        resource.owner = tags.get("owner") or tags.get("serviceowner")
        count += 1
    db.commit()
    return count


def upsert_budgets(db, subscription_id: str, rows: list[dict]) -> int:
    from sqlalchemy import select

    subscription_id = subscription_id.lower()
    provider = db.scalar(select(Provider).where(Provider.name == "Azure"))
    account = db.scalar(select(Subscription).where(Subscription.provider_id == provider.id, Subscription.external_account_id == subscription_id)) if provider else None
    if account is None:
        raise ValueError("Import Azure inventory before budgets")
    count = 0
    active_ids = set()
    for row in rows:
        external_id = str(row.get("id") or "")
        if not external_id.lower().startswith(f"/subscriptions/{subscription_id}/"):
            continue
        props = row.get("properties") or {}
        if props.get("timeGrain") != "Monthly" or props.get("category") != "Cost":
            continue
        period = props.get("timePeriod") or {}
        if period.get("startDate", "")[:10] > date.today().isoformat() or period.get("endDate", "9999")[:10] < date.today().isoformat():
            continue
        currency = (props.get("currentSpend") or {}).get("unit")
        if not currency or len(currency) != 3:
            continue
        parts = external_id.lower().split("/resourcegroups/")
        scope_type = "resource_group" if len(parts) == 2 else "subscription"
        scope_key = parts[1].split("/", 1)[0] if len(parts) == 2 else subscription_id
        budget = db.scalar(select(ScopedBudget).where(ScopedBudget.external_id == external_id))
        if budget is None:
            budget = ScopedBudget(provider_id=provider.id, subscription_id=account.id, external_id=external_id)
            db.add(budget)
        budget.scope_type = scope_type
        budget.scope_key = scope_key
        budget.name = str(row.get("name") or "Azure budget")[:160]
        budget.monthly_limit = Decimal(str(props["amount"]))
        budget.currency = currency.upper()
        budget.source = "Azure"
        budget.refreshed_at = utcnow()
        active_ids.add(external_id)
        count += 1
    for stale in db.scalars(select(ScopedBudget).where(ScopedBudget.subscription_id == account.id, ScopedBudget.source == "Azure")):
        if stale.external_id not in active_ids:
            db.delete(stale)
    db.commit()
    return count
