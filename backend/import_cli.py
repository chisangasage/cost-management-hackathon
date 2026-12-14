import argparse
import csv
import json
import os
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select

from backend.connectors.azure_costs import AzureCostConnector, upsert_budgets, upsert_inventory
from backend.connectors.azure_identity import azure_account
from backend.connectors.azure_metrics import fetch_vm_cpu, upsert_vm_cpu
from backend.connectors.csv_costs import read_cost_csv
from backend.connectors.openai_costs import OpenAICostConnector
from backend.database import DATA_MODE, SessionLocal
from backend.ingest import import_records
from backend.models import Budget, CreditPool, IngestionRun, Provider, Resource, Subscription, UsageDaily
from backend.schemas import ImportInput


def main():
    parser = argparse.ArgumentParser(description="Import authorized cost records")
    sub = parser.add_subparsers(dest="command", required=True)
    csv_command = sub.add_parser("csv")
    csv_command.add_argument("path", type=Path)
    csv_command.add_argument("--source", required=True)
    csv_command.add_argument("--provider")
    csv_command.add_argument("--azure-export", action="store_true")
    openai_command = sub.add_parser("openai")
    openai_command.add_argument("--start", type=date.fromisoformat, default=date.today() - timedelta(days=7))
    openai_command.add_argument("--end", type=date.fromisoformat, default=date.today() + timedelta(days=1))
    azure_command = sub.add_parser("azure")
    azure_command.add_argument("--subscription", required=True, help="Explicit Azure subscription UUID")
    azure_command.add_argument("--start", type=date.fromisoformat, default=date.today() - timedelta(days=60))
    azure_command.add_argument("--end", type=date.fromisoformat, default=date.today() + timedelta(days=1))
    azure_command.add_argument("--dry-run", action="store_true", help="Check access and counts without writing data")
    azure_command.add_argument("--no-inventory", action="store_true")
    metrics_command = sub.add_parser("azure-metrics", help="Import MCPP VM daily CPU usage")
    metrics_command.add_argument("--subscription", required=True)
    metrics_command.add_argument("--start", type=date.fromisoformat, default=date.today() - timedelta(days=90))
    metrics_command.add_argument("--end", type=date.fromisoformat, default=date.today())
    metrics_command.add_argument("--dry-run", action="store_true")
    credits_command = sub.add_parser("credit", help="Record a verified credit or quota balance")
    credits_command.add_argument("--provider", required=True)
    credits_command.add_argument("--name", required=True)
    credits_command.add_argument("--remaining", type=Decimal, required=True)
    credits_command.add_argument("--unit", required=True)
    credits_command.add_argument("--as-of", type=date.fromisoformat, required=True)
    credits_command.add_argument("--source", required=True)
    credits_command.add_argument("--usage-metric")
    credits_command.add_argument("--resource-id")
    usage_command = sub.add_parser("usage-csv", help="Import resource usage records")
    usage_command.add_argument("path", type=Path)
    usage_command.add_argument("--source", required=True)
    budget_command = sub.add_parser("budget", help="Set an approved monthly budget")
    budget_command.add_argument("--name", default="All providers")
    budget_command.add_argument("--amount", type=Decimal, required=True)
    budget_command.add_argument("--currency", required=True)
    args = parser.parse_args()
    if args.command == "azure-metrics":
        if DATA_MODE != "live":
            raise SystemExit("Azure metrics require the separate live database")
        allowed_subscription = os.getenv("ZIG_AZURE_SUBSCRIPTION_ID")
        if not allowed_subscription or args.subscription.lower() != allowed_subscription.lower():
            raise SystemExit("Azure subscription is outside ZIG_AZURE_SUBSCRIPTION_ID")
        account = azure_account(args.subscription)
        with SessionLocal() as db:
            subscription = db.scalar(select(Subscription).where(Subscription.external_account_id == account["id"].lower()))
            if subscription is None:
                raise SystemExit("Import MCPP inventory before Azure Monitor metrics")
            resources = db.scalars(select(Resource).where(Resource.subscription_id == subscription.id, Resource.kind == "microsoft.compute/virtualmachines")).all()
            records, raw, errors = fetch_vm_cpu(account["id"], resources, args.start, args.end)
            if args.dry_run:
                print({"virtual_machines": len(resources), "metric_points": len(records), "errors": errors, "written": False})
                return
            if errors and not records:
                raise SystemExit(f"Azure Monitor returned no usable VM CPU records; {len(errors)} request(s) failed")
            archive = Path("data/raw/azure") / account["id"]
            archive.mkdir(parents=True, exist_ok=True)
            (archive / f"vm-cpu-{args.start}-{args.end}.json").write_text(json.dumps(raw, indent=2), encoding="utf-8")
            print(upsert_vm_cpu(db, records, f"azure-monitor:{account['id']}", args.end))
            if errors:
                print({"metric_errors": errors})
        return
    if args.command in {"credit", "usage-csv", "budget"}:
        if DATA_MODE != "live":
            raise SystemExit("This command requires the separate live database")
        with SessionLocal() as db:
            if args.command == "credit":
                if args.remaining < 0:
                    raise SystemExit("Remaining balance must be nonnegative")
                provider = db.scalar(select(Provider).where(Provider.name == args.provider))
                if provider is None:
                    provider = Provider(name=args.provider)
                    db.add(provider)
                    db.flush()
                pool = db.scalar(select(CreditPool).where(CreditPool.provider_id == provider.id, CreditPool.name == args.name))
                if pool is None:
                    pool = CreditPool(provider_id=provider.id, name=args.name)
                    db.add(pool)
                pool.remaining = args.remaining
                pool.unit = args.unit.upper() if len(args.unit) == 3 else args.unit
                pool.balance_as_of = args.as_of
                pool.usage_metric = args.usage_metric
                pool.resource_external_id = args.resource_id
                pool.source = args.source
                pool.updated_at = datetime.now(timezone.utc)
                db.commit()
                print({"credit_pool": args.name, "provider": args.provider, "remaining": str(args.remaining), "unit": pool.unit})
            elif args.command == "budget":
                if args.amount <= 0 or len(args.currency) != 3:
                    raise SystemExit("Budget must be positive with a 3-letter currency")
                currency = args.currency.upper()
                budget = db.scalar(select(Budget).where(Budget.name == args.name, Budget.currency == currency))
                if budget is None:
                    budget = Budget(name=args.name, currency=currency, monthly_limit=args.amount, synthetic=False)
                    db.add(budget)
                else:
                    budget.monthly_limit = args.amount
                db.commit()
                print({"budget": args.name, "monthly_limit": str(args.amount), "currency": currency})
            else:
                with args.path.open("r", encoding="utf-8-sig", newline="") as handle:
                    rows = list(csv.DictReader(handle))
                if not rows:
                    raise SystemExit("Usage CSV has no records")
                seen = inserted = updated = 0
                for row in rows:
                    try:
                        provider = db.scalar(select(Provider).where(Provider.name == row["provider"]))
                        resource = db.scalar(select(Resource).where(Resource.provider_id == provider.id, Resource.external_id == row["resource_id"])) if provider else None
                        if resource is None:
                            raise ValueError("resource is not in the authorized inventory")
                        usage_date = date.fromisoformat(row["date"])
                        quantity = Decimal(row["quantity"])
                        metric, unit = row["metric"], row["unit"]
                        if not metric or not unit:
                            raise ValueError("metric and unit are required")
                    except (KeyError, ValueError) as exc:
                        db.rollback()
                        raise SystemExit(f"Invalid usage CSV row {seen + 2}: {exc}") from exc
                    usage = db.scalar(select(UsageDaily).where(UsageDaily.resource_id == resource.id, UsageDaily.usage_date == usage_date, UsageDaily.metric == metric))
                    if usage is None:
                        db.add(UsageDaily(resource_id=resource.id, usage_date=usage_date, metric=metric, quantity=quantity, unit=unit))
                        inserted += 1
                    elif usage.quantity != quantity or usage.unit != unit:
                        usage.quantity, usage.unit = quantity, unit
                        updated += 1
                    seen += 1
                db.add(IngestionRun(source=args.source, status="success", records_seen=seen, records_inserted=inserted, records_updated=updated, finished_at=datetime.now(timezone.utc)))
                db.commit()
                print({"records_seen": seen, "records_inserted": inserted, "records_updated": updated})
        return
    if args.command == "azure":
        if DATA_MODE != "live":
            raise SystemExit("Azure imports require ZIG_DATA_MODE=live and a separate live database")
        allowed_subscription = os.getenv("ZIG_AZURE_SUBSCRIPTION_ID")
        if not allowed_subscription or args.subscription.lower() != allowed_subscription.lower():
            raise SystemExit("Azure subscription is outside ZIG_AZURE_SUBSCRIPTION_ID")
        account = azure_account(args.subscription)
        connector = AzureCostConnector(account["id"])
        pages = connector.fetch(args.start, args.end)
        records = [row for row in connector.normalize(pages) if args.start <= row.usage_date < args.end]
        inventory = [] if args.no_inventory else connector.fetch_inventory()
        budgets = connector.fetch_budgets()
        if args.dry_run:
            print({"subscription": account["name"], "cost_rows": len(records), "inventory_resources": len(inventory), "azure_budgets": len(budgets), "currencies": sorted({row.currency for row in records}), "written": False})
            return
        raw = Path("data/raw/azure") / account["id"]
        raw.mkdir(parents=True, exist_ok=True)
        (raw / f"costs-{args.start}-{args.end}.json").write_text(json.dumps(pages, indent=2), encoding="utf-8")
        if inventory:
            (raw / f"inventory-{date.today()}.json").write_text(json.dumps(inventory, indent=2), encoding="utf-8")
        (raw / f"budgets-{date.today()}.json").write_text(json.dumps(budgets, indent=2), encoding="utf-8")
        with SessionLocal() as db:
            print({"inventory_resources": upsert_inventory(db, account["id"], account["name"], inventory)})
            print({"azure_budgets": upsert_budgets(db, account["id"], budgets)})
            for index in range(0, len(records), 5000):
                print(import_records(db, ImportInput(source=f"azure-query:{account['id']}", records=records[index:index + 5000])))
        return
    if args.command == "csv":
        records = read_cost_csv(args.path, provider=args.provider, azure_export=args.azure_export)
        if DATA_MODE == "live":
            allowed_subscription = os.getenv("ZIG_AZURE_SUBSCRIPTION_ID", "").lower()
            for record in records:
                if record.provider.lower() == "azure" and record.subscription_external_id != allowed_subscription:
                    raise SystemExit("Azure CSV rows must identify the allowed subscription")
        source = args.source
    else:
        if DATA_MODE != "live":
            raise SystemExit("OpenAI imports require ZIG_DATA_MODE=live and a separate live database")
        connector = OpenAICostConnector()
        pages = connector.fetch(args.start, args.end)
        raw = Path("data/raw")
        raw.mkdir(parents=True, exist_ok=True)
        (raw / f"openai-costs-{args.start}-{args.end}.json").write_text(json.dumps(pages, indent=2), encoding="utf-8")
        records = connector.normalize(pages)
        source = "openai-organization-costs"
    if not records:
        print("No cost records returned")
        return
    with SessionLocal() as db:
        print(import_records(db, ImportInput(source=source, records=records)))


if __name__ == "__main__":
    main()

