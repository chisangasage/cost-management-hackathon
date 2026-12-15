"""Load Azure costs for every subscription the service principal can read into charge_lines.

The tenant billing refresh (forecasting.azure_billing) already fetches daily Actual Cost for all
enabled subscriptions into data/forecasting/azure_actual_costs.csv, but only the forecasting
reports read it. This puts the same rows into charge_lines so Overview and Cloud can show them,
the way ARM's AzureCostSyncHostedService fills its cost tables for every subscription.

Days that already have resource-level rows from `import_cli azure` (the single-subscription
Cost Management import) are skipped, so nothing is counted twice.
"""

import argparse
import csv
import hashlib
import logging
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.ingest import import_records
from backend.models import ChargeLine, Provider, Subscription
from backend.schemas import ChargeInput, ImportInput

log = logging.getLogger(__name__)
SNAPSHOT = Path("data/forecasting/azure_actual_costs.csv")
SOURCE = "azure-tenant-billing"
CHUNK = 5000


def _covered_days(db: Session) -> set[tuple[str, date]]:
    """(subscription id, day) pairs already loaded by the per-subscription Cost Management import."""
    rows = db.execute(select(Subscription.external_account_id, ChargeLine.usage_date).distinct()
                      .join(Subscription, ChargeLine.subscription_id == Subscription.id)
                      .where(ChargeLine.source.like("azure-query:%")))
    return {(account.lower(), day) for account, day in rows if account}


def _key(row: dict) -> str:
    # One row per day, subscription, resource group, resource and currency in the snapshot.
    # A stable key means a revised amount updates the same charge line instead of adding one.
    identity = "|".join(row[field].lower() for field in ("SubscriptionId", "ResourceGroup", "ResourceId", "BillingCurrencyCode"))
    return f"azure-tenant:{row['Date'][:10]}:{hashlib.sha256(identity.encode()).hexdigest()[:32]}"


def read_snapshot(path: Path, covered: set[tuple[str, date]]) -> tuple[list[ChargeInput], dict[str, str], int]:
    charges, names, skipped = [], {}, 0
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            subscription, day = row["SubscriptionId"].lower(), date.fromisoformat(row["Date"][:10])
            names[subscription] = row.get("SubscriptionName") or subscription
            if (subscription, day) in covered:
                skipped += 1
                continue
            try:
                amount = Decimal(row["CostInBillingCurrency"])
            except InvalidOperation:
                continue
            charges.append(ChargeInput(provider="Azure", source_key=_key(row), usage_date=day, amount=amount,
                                       currency=row["BillingCurrencyCode"], resource_external_id=row["ResourceId"] or None,
                                       subscription_external_id=subscription))
    return charges, names, skipped


def load_tenant_costs(db: Session, path: Path = SNAPSHOT) -> dict:
    """Upsert the tenant billing snapshot into charge_lines. Safe to run again: it only updates changes."""
    if not path.exists():
        return {"loaded": False, "reason": "No Azure billing snapshot yet. Run the tenant billing refresh first."}
    charges, names, skipped = read_snapshot(path, _covered_days(db))
    totals = {"records_inserted": 0, "records_updated": 0}
    for index in range(0, len(charges), CHUNK):
        result = import_records(db, ImportInput(source=SOURCE, records=charges[index:index + CHUNK]))
        for field in totals:
            totals[field] += result[field]
    # Name the Azure accounts the importer created (it only knows their IDs).
    azure = db.scalar(select(Provider).where(Provider.name == "Azure"))
    if azure:
        for account in db.scalars(select(Subscription).where(Subscription.provider_id == azure.id, Subscription.external_account_id.is_not(None))):
            name = names.get(account.external_account_id.lower())
            if name and account.name != name:
                account.name = name
        db.commit()
    return {"loaded": True, "rows": len(charges), "skipped_already_imported": skipped, "subscriptions": len(names), **totals}


def sync_azure(db: Session, today: date) -> dict:
    """Refresh billing for every enabled subscription, then load it. Errors come back in plain words."""
    from backend.connectors.azure_identity import AzureIdentityError
    from forecasting.azure_billing import collect_tenant_billing
    try:
        collect_tenant_billing(today)
    except (AzureIdentityError, OSError) as exc:
        log.warning("Azure billing refresh failed: %s", exc)
        return {"error": "Azure billing couldn't be refreshed; showing the last saved costs.", **load_tenant_costs(db)}
    return load_tenant_costs(db)


def main():
    parser = argparse.ArgumentParser(description="Load Azure costs for every visible subscription into the workspace")
    parser.add_argument("--no-fetch", action="store_true", help="Load the saved snapshot without calling Azure")
    args = parser.parse_args()
    from backend.database import DATA_MODE, SessionLocal
    if DATA_MODE != "live":
        raise SystemExit("Azure costs load only into the live database (ZIG_ENV_FILE=.env.live)")
    with SessionLocal() as db:
        print(load_tenant_costs(db) if args.no_fetch else sync_azure(db, date.today()))


if __name__ == "__main__":
    main()
