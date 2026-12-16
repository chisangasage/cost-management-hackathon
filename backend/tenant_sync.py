"""Refresh tenant-wide Azure inventory, cost lines, budgets, and VM observations."""

from datetime import date, timedelta

import httpx
from sqlalchemy import delete, select

from backend.connectors.azure_costs import AzureCostConnector, upsert_budgets, upsert_inventory
from backend.connectors.azure_identity import AzureIdentityError, expected_subscriptions, list_azure_subscriptions
from backend.connectors.azure_metrics import fetch_vm_cpu, upsert_vm_cpu
from backend.database import SessionLocal
from backend.ingest import import_records
from backend.models import ChargeLine, Provider, Resource, SourceSnapshot, Subscription, utcnow
from backend.schemas import ImportInput


def _status(error):
    if isinstance(error, httpx.HTTPStatusError) and error.response.status_code in (401, 403):
        return "access_denied"
    if isinstance(error, httpx.HTTPStatusError) and error.response.status_code == 429:
        return "rate_limited"
    return "failed"


def _account_sync(account: dict, end: date, *, force: bool = False) -> dict:
    key, name = account["id"], account["name"]
    source = f"azure-query:{key}"
    with SessionLocal() as db, httpx.Client(timeout=45) as client:
        snapshot = db.get(SourceSnapshot, f"azure:{key}")
        previous = snapshot.evidence if snapshot else {}
        through = previous.get("cost_through")
        if not force and previous.get("status") == "current" and through == (end - timedelta(days=1)).isoformat():
            return previous
        start = end - timedelta(days=7)
        if through:
            start = min(start, date.fromisoformat(through) + timedelta(days=1))
        else:
            start = end - timedelta(days=30)
        start = max(start, end - timedelta(days=120))
        evidence = {"subscription_id": key, "name": name, "cost_through": through}
        connector = AzureCostConnector(key, client=client)
        try:
            inventory = connector.fetch_inventory()
            evidence["inventory_rows"] = upsert_inventory(db, key, name, inventory)
            evidence["inventory"] = "current"
        except (AzureIdentityError, httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            evidence["inventory"] = _status(exc)
            upsert_inventory(db, key, name, [])
        subscription = db.scalar(select(Subscription).join(Provider).where(
            Provider.name == "Azure", Subscription.external_account_id == key))
        try:
            records = [row for row in connector.normalize(connector.fetch(start, end)) if start <= row.usage_date < end]
            for index in range(0, len(records), 5000):
                import_records(db, ImportInput(source=source, records=records[index:index + 5000]), commit=False)
            seen = {row.source_key for row in records}
            previous_keys = db.execute(select(ChargeLine.id, ChargeLine.source_key).where(
                ChargeLine.subscription_id == subscription.id, ChargeLine.usage_date >= start,
                ChargeLine.usage_date < end, ChargeLine.source_key.like("azure-query:%"))).all()
            removed = [line_id for line_id, source_key in previous_keys if source_key not in seen]
            if removed:
                db.execute(delete(ChargeLine).where(ChargeLine.id.in_(removed)))
            evidence.update(cost="current", cost_through=(end - timedelta(days=1)).isoformat(), cost_rows=len(records))
            db.commit()
        except (AzureIdentityError, httpx.HTTPError, ValueError, ArithmeticError, KeyError, TypeError) as exc:
            db.rollback()
            evidence["cost"] = _status(exc)
        try:
            evidence["budget_rows"] = upsert_budgets(db, key, connector.fetch_budgets())
            evidence["budgets"] = "current"
        except (AzureIdentityError, httpx.HTTPError, ValueError, ArithmeticError, KeyError, TypeError) as exc:
            db.rollback()
            evidence["budgets"] = _status(exc)
        try:
            resources = list(db.scalars(select(Resource).where(Resource.subscription_id == subscription.id,
                                                              Resource.kind == "microsoft.compute/virtualmachines")))
            observations, _, errors = fetch_vm_cpu(key, resources, end - timedelta(days=7), end, client=client) if resources else ([], [], [])
            if observations:
                upsert_vm_cpu(db, observations, f"azure-monitor:{key}", end)
            evidence["metrics"] = "partial" if errors else "current"
        except (AzureIdentityError, httpx.HTTPError, ValueError, ArithmeticError, KeyError, TypeError) as exc:
            db.rollback()
            evidence["metrics"] = _status(exc)
        evidence["status"] = "current" if all(evidence[field] == "current" for field in ("cost", "budgets", "inventory", "metrics")) else "partial"
        if snapshot is None:
            snapshot = SourceSnapshot(source=f"azure:{key}")
            db.add(snapshot)
        snapshot.status, snapshot.checked_at, snapshot.evidence = evidence["status"], utcnow(), evidence
        if evidence["cost"] == "current":
            snapshot.succeeded_at = utcnow()
        db.commit()
        return evidence


def refresh_tenant(end: date, *, force: bool = False) -> list[dict]:
    accounts = [row for row in list_azure_subscriptions() if row["state"] == "Enabled"]
    visible = {row["id"] for row in accounts}
    results = [_account_sync(account, end, force=force) for account in accounts]
    results.extend({"subscription_id": key, "name": name, "status": "access_denied"}
                   for key, name in expected_subscriptions().items() if key not in visible)
    return results
