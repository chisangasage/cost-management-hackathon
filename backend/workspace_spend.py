"""Report observed costs in the Overview and the Azure subscription register."""

import os
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Iterator, Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.connectors.microsoft_licenses import license_cache
from backend.connectors.azure_identity import expected_subscriptions
from backend.database import get_db
from backend.recurring_charges import SOURCE as REGISTER_SOURCE
from backend.models import ChargeLine, Provider, Resource, SourceSnapshot, Subscription
from backend.predictive_scans import store as scan_store
from forecasting.azure_billing import billing_store
from forecasting.deployment_changes import SERVICE_NAMES

router = APIRouter()
SpendDimension = Literal["service", "location", "resource", "group", "subscription", "vendor"]
SpendPeriod = Literal["month", "7", "30", "90"]
ResourceSpendPeriod = Literal["month", "last_month", "7", "30", "90"]


@dataclass(frozen=True)
class ReportedCharge:
    day: str
    provider: str
    account: str
    account_name: str | None
    group: str
    resource: str
    name: str | None
    kind: str | None
    location: str | None
    amount: Decimal
    source: str


def source_summary(provider: str, subscription_id: str | None, subscription: str | None, status: str | None = None) -> dict:
    return {"provider": provider, "subscription_id": subscription_id, "subscription": subscription,
            "sync_status": status, "queried_days": None, "costs": {}}


def azure_accounts() -> dict[str, str]:
    with scan_store.state() as state:
        scan = state.get("last_scan") or {}
    accounts = {row["id"]: row["name"] for row in scan.get("subscriptions", []) if row.get("id")}
    # Earlier scans saved the subscription ID only in the billing section.
    if not accounts:
        accounts = {row["subscription_id"]: row["subscription"] for row in scan.get("billing_coverage", [])}
    return {**expected_subscriptions(), **accounts}


def summarize_spend(db: Session, end: date, *, accounts: dict[str, str], coverage: list[dict],
                    covered: dict[str, set[str]]) -> dict:
    start = end.replace(day=1)
    sources = {("Azure", account): source_summary("Azure", account, name, "unavailable")
               for account, name in accounts.items()}
    for row in coverage:
        account = row["subscription_id"]
        source = source_summary("Azure", account, row["subscription"], row["status"])
        source["queried_days"] = row["queried_days"]
        source["costs"] = {currency: {"amount": Decimal(amount), "through": row["currency_dates"][currency]}
                           for currency, amount in row["totals"].items()}
        sources["Azure", account] = source

    query = (select(Provider.name, Subscription.external_account_id, Subscription.name, ChargeLine.currency,
                    ChargeLine.usage_date, func.sum(ChargeLine.amount))
             .select_from(ChargeLine).join(Provider, ChargeLine.provider_id == Provider.id)
             .outerjoin(Subscription, ChargeLine.subscription_id == Subscription.id)
             .where(ChargeLine.usage_date >= start, ChargeLine.usage_date < end, ChargeLine.synthetic.is_(False), ChargeLine.source != REGISTER_SOURCE)
             .group_by(Provider.name, Subscription.external_account_id, Subscription.name,
                       ChargeLine.currency, ChargeLine.usage_date))
    any_covered = set().union(*covered.values())
    for provider, account, name, currency, day, amount in db.execute(query):
        azure = provider.casefold() == "azure"
        provider = "Azure" if azure else provider
        account = account.lower() if azure and account else None
        iso_day = day.isoformat()
        if azure and iso_day in (covered.get(account, set()) if account else any_covered):
            continue
        key = (provider, account)
        if key not in sources:
            sources[key] = source_summary(provider, account, name if account else None)
        costs = sources[key]["costs"]
        current = costs.setdefault(currency, {"amount": Decimal(0), "through": iso_day})
        current["amount"] += amount
        current["through"] = max(current["through"], iso_day)

    return {"month_start": start.isoformat(), "through": (end - timedelta(days=1)).isoformat(),
            "sources": sorted(sources.values(), key=lambda row: (row["provider"], row["subscription"] or ""))}


@router.get("/intelligence/workspace-spend")
def workspace_spend(db: Session = Depends(get_db)):
    end = datetime.now(timezone.utc).date()
    accounts = azure_accounts()
    coverage, covered = [], {}
    if billing_store.available():
        coverage, covered = billing_store.period_snapshot(list(accounts) or None, end.replace(day=1), end)
    return summarize_spend(db, end, accounts=accounts, coverage=coverage, covered=covered)


def _breakdown_key(dimension: SpendDimension, provider: str, account: str, account_name: str, group: str,
                   resource: str, name: str, kind: str, location: str) -> tuple[str, str]:
    if dimension == "service":
        service = azure_service(kind) if provider == "Azure" else provider
        return service, service
    if dimension == "location":
        label = "Global" if location == "global" else location or "Location unavailable"
        return label, label
    if dimension == "resource":
        return f"{provider}:{resource}", name or "Charges without a resource ID"
    if dimension == "group":
        return (f"{account}:{group}", group) if group else ("", "Resource group unavailable")
    if dimension == "subscription":
        return account or provider, account_name or ("Azure subscription unavailable" if provider == "Azure" else provider)
    return provider, provider


def azure_service(kind: str | None) -> str:
    return SERVICE_NAMES.get((kind or "").casefold(), kind) or "Azure service unavailable"


def _azure_scope(resource: str) -> tuple[str, str, str]:
    path = resource.casefold().split("/")
    account = path[2] if len(path) > 2 and path[1] == "subscriptions" else ""
    group = path[4] if account and len(path) > 4 and path[3] == "resourcegroups" else ""
    provider_path = resource.casefold().rsplit("/providers/", 1)
    parts = provider_path[-1].split("/") if len(provider_path) == 2 else []
    return account, group, "/".join(parts[:1] + parts[1::2])


def _spend_charges(db: Session, start: date, end: date, *, currency: str, provider: str,
                   subscription: str, accounts: dict[str, str]) -> Iterator[ReportedCharge]:
    charges = []
    covered = {}
    if provider in {"", "Azure"} and billing_store.available():
        account_ids = [subscription] if subscription else list(accounts) or None
        charges, covered = billing_store.charge_snapshot(account_ids, currency, start, end)
    if charges:
        inventory = {key.casefold(): (name, kind, location) for key, name, kind, location in db.execute(
            select(Resource.external_id, Resource.name, Resource.kind, Resource.location).join(Provider).where(
                Provider.name == "Azure", Resource.synthetic.is_(False)))}
        for account, day, group, resource, amount in charges:
            _, resource_group, resource_kind = _azure_scope(resource)
            name, kind, location = inventory.get(resource.casefold(), (resource.rsplit("/", 1)[-1], None, None))
            yield ReportedCharge(day, "Azure", account, accounts.get(account, account), resource_group or group, resource,
                                 name, resource_kind if kind in {None, "", "unknown"} else kind, location, amount, "cost_management")

    query = (select(ChargeLine.usage_date, Provider.name, Subscription.external_account_id, Subscription.name,
                    Resource.external_id, Resource.name, Resource.kind, Resource.location, func.sum(ChargeLine.amount))
             .select_from(ChargeLine).join(Provider, ChargeLine.provider_id == Provider.id)
             .outerjoin(Subscription, ChargeLine.subscription_id == Subscription.id)
             .outerjoin(Resource, ChargeLine.resource_id == Resource.id)
             .where(ChargeLine.usage_date >= start, ChargeLine.usage_date < end, ChargeLine.synthetic.is_(False), ChargeLine.source != REGISTER_SOURCE, ChargeLine.currency == currency)
             .group_by(ChargeLine.usage_date, Provider.name, Subscription.external_account_id, Subscription.name,
                       Resource.external_id, Resource.name, Resource.kind, Resource.location))
    if provider:
        query = query.where(Provider.name == provider)
    if subscription:
        query = query.where(Provider.name == "Azure", Subscription.external_account_id == subscription)
    any_covered = set().union(*covered.values())
    for day, vendor, account, account_name, resource, name, kind, location, amount in db.execute(query):
        day_key = day.isoformat()
        azure = vendor == "Azure"
        resource = resource or ""
        resource_account, group, resource_kind = _azure_scope(resource) if azure else ("", "", "")
        account = (account or resource_account).lower() if azure else ""
        if azure and day_key in (covered.get(account, set()) if account else any_covered):
            continue
        yield ReportedCharge(day_key, vendor, account, accounts.get(account, account_name or account) if azure else "",
                             group, resource, name, (resource_kind if kind in {None, "", "unknown"} else kind) if azure else "",
                             location, amount, "imported")


def summarize_spend_chart(db: Session, start: date, end: date, *, currency: str, dimension: SpendDimension,
                          provider: str = "", subscription: str = "", accounts: dict[str, str]) -> dict:
    groups = defaultdict(lambda: defaultdict(Decimal))
    names = {}
    details = {}
    for charge in _spend_charges(db, start, end, currency=currency, provider=provider, subscription=subscription, accounts=accounts):
        key, title = _breakdown_key(dimension, charge.provider, charge.account, charge.account_name, charge.group,
                                    charge.resource, charge.name, charge.kind, charge.location)
        names[key] = title
        details[key] = (charge.group or charge.account_name or charge.provider) if dimension == "resource" and charge.resource else (
            charge.account_name if dimension == "group" and charge.group else None)
        groups[key][charge.day] += charge.amount

    series = [{"id": key, "name": names[key], "detail": details[key], "total": float(sum(daily.values())),
               "daily": {day: float(amount) for day, amount in daily.items()}} for key, daily in groups.items()]
    return {"from_date": start, "through_date": end - timedelta(days=1), "currency": currency,
            "series": sorted(series, key=lambda item: (-item["total"], item["name"].casefold(), item["id"]))}


def summarize_azure_resource_spend(db: Session, start: date, end: date, *, currency: str, accounts: dict[str, str]) -> dict:
    costs = defaultdict(lambda: defaultdict(Decimal))
    sources = defaultdict(set)
    metadata: dict[tuple[str, str, str], ReportedCharge] = {}
    for charge in _spend_charges(db, start, end, currency=currency, provider="Azure", subscription="", accounts=accounts):
        resource = charge.resource.casefold()
        key = (charge.account, "" if resource else charge.group.casefold(), resource)
        previous = metadata.get(key)
        if previous is None or (not previous.location and charge.location):
            metadata[key] = charge
        costs[key][charge.day] += charge.amount
        sources[key].add(charge.source)

    rows = []
    for key, daily in costs.items():
        charge = metadata[key]
        rows.append({"id": ":".join(key), "resource_id": charge.resource or None,
                     "name": charge.name or charge.resource.rsplit("/", 1)[-1] or "Charges without a resource ID",
                     "subscription_id": charge.account or None, "subscription": charge.account_name or None,
                     "resource_group": charge.group or None, "service": azure_service(charge.kind) if charge.kind else None,
                     "resource_type": charge.kind or None, "region": charge.location or None,
                     "total": float(sum(daily.values())), "last_reported_date": max(daily),
                     "daily": {day: float(amount) for day, amount in sorted(daily.items())},
                     "sources": sorted(sources[key])})
    return {"from_date": start, "through_date": end - timedelta(days=1), "currency": currency,
            "rows": sorted(rows, key=lambda row: (-row["total"], row["name"].casefold(),
                                                   row["subscription_id"] or "", row["resource_id"] or ""))}


@router.get("/intelligence/workspace-spend/chart")
def workspace_spend_chart(currency: str = Query("USD", pattern="^[A-Z]{3}$"), dimension: SpendDimension = "service",
                          period: SpendPeriod = "month", provider: str = Query("", max_length=100),
                          subscription: str = Query("", max_length=160), db: Session = Depends(get_db)):
    end = datetime.now(timezone.utc).date()
    start = end.replace(day=1) if period == "month" else end - timedelta(days=int(period))
    return summarize_spend_chart(db, start, end, currency=currency, dimension=dimension, provider=provider,
                                 subscription=subscription.lower(), accounts=azure_accounts())


@router.get("/intelligence/workspace-spend/azure-resources")
def azure_resource_spend(currency: str = Query("USD", pattern="^[A-Z]{3}$"), period: ResourceSpendPeriod = "month",
                         db: Session = Depends(get_db)):
    end = datetime.now(timezone.utc).date()
    if period == "last_month":
        end = end.replace(day=1)
        start = (end - timedelta(days=1)).replace(day=1)
    else:
        start = end.replace(day=1) if period == "month" else end - timedelta(days=int(period))
    return {"period": period, **summarize_azure_resource_spend(db, start, end, currency=currency, accounts=azure_accounts())}

@router.get("/intelligence/microsoft-licenses")
def microsoft_licenses(db: Session = Depends(get_db)):
    snapshot = db.get(SourceSnapshot, "microsoft365")
    if snapshot and snapshot.succeeded_at:
        return {"status": "current" if snapshot.status in {"current", "partial"} else "cached",
                "as_of": snapshot.succeeded_at, "rows": snapshot.evidence.get("seats", [])}
    if os.getenv("ZIG_EXTERNAL_WORKER") != "1":
        return license_cache.get()
    return {"status": "unavailable", "as_of": None, "rows": []}
