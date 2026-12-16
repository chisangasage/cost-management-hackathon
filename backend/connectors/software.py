"""Scheduled read-only software licensing, organization usage, and costs."""

import csv
import re
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from io import StringIO
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select

from backend.connectors.azure_identity import GRAPH, AzureIdentityError, graph_token, service_token
from backend.connectors.microsoft_licenses import read_licenses
from backend.connectors.openai_costs import OpenAICostConnector
from backend.database import SessionLocal
from backend.ingest import import_records
from backend.integration_settings import IntegrationSettingsError, configuration
from backend.models import ChargeLine, Provider, Resource, SourceSnapshot, Subscription, UsageDaily, utcnow
from backend.operational import exclusive_job
from backend.schemas import ChargeInput, ImportInput

SOURCES = {
    "microsoft365": "Microsoft 365",
    "azure-devops": "Azure DevOps",
    "openai": "OpenAI",
    "claude": "Claude",
}
DEVOPS_AUDIENCE = "499b84ac-1321-427f-aa17-267ca6975798"


class Unconfigured(RuntimeError):
    pass


def get_pages(client, url, params, headers, *, cursor_key="next_page", request_key="page", flag="has_more"):
    seen = set()
    for _ in range(2500):
        response = client.get(url, params=params, headers=headers)
        response.raise_for_status()
        page = response.json()
        yield page
        cursor = page.get(cursor_key)
        if flag and not page.get(flag, bool(cursor)):
            return
        if not flag and not cursor:
            return
        if not isinstance(cursor, str) or cursor in seen:
            raise ValueError("Provider returned an invalid pagination cursor.")
        seen.add(cursor)
        params = {**params, request_key: cursor}
    raise ValueError("Provider pagination exceeded the supported limit.")


def _office_activity(client, token):
    report = client.get(f"{GRAPH}/v1.0/reports/getOffice365ActiveUserDetail(period='D30')",
                        headers={"Authorization": f"Bearer {token}"})
    if report.status_code == 302:
        location = report.headers.get("location", "")
        target = urlsplit(location)
        if target.scheme != "https" or target.hostname not in {"reports.office.com", "reports.office365.com"} or target.username:
            raise ValueError("Microsoft Graph returned an unexpected report download host.")
        report = client.get(location)
    report.raise_for_status()
    rows = csv.DictReader(StringIO(report.content.decode("utf-8-sig")))
    if not rows.fieldnames or "Assigned Products" not in rows.fieldnames:
        raise ValueError("Microsoft Graph returned an unexpected activity report.")
    assigned, active = Counter(), Counter()
    latest = ""
    for row in rows:
        if (row.get("Is Deleted") or "").lower() == "true":
            continue
        refreshed = row.get("Report Refresh Date") or ""
        latest = max(latest, refreshed)
        threshold = date.fromisoformat(refreshed) - timedelta(days=29) if refreshed else date.max
        used = any(date.fromisoformat(value) >= threshold for key, value in row.items()
                   if key and key.endswith("Last Activity Date") and value)
        for product in set(re.split(r"\s*[+;]\s*", row.get("Assigned Products") or "")) - {""}:
            assigned[product.casefold()] += 1
            if used:
                active[product.casefold()] += 1
    return assigned, active, latest or None


def _microsoft(client, _start, _end):
    token = graph_token()
    rows = read_licenses(client, token)
    activity_status = "current"
    try:
        assigned, active, through = _office_activity(client, token)
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
        assigned, active, through = {}, {}, None
        activity_status = ("access_denied" if isinstance(exc, httpx.HTTPStatusError)
                           and exc.response.status_code in {401, 403} else "unavailable")
    for row in rows:
        key = row["name"].casefold()
        row.update(key=f'microsoft365:{row["sku"]}', active=active.get(key, 0) if key in assigned else None,
                   activity_through=through if key in assigned else None)
    return {"seats": rows, "activity_status": activity_status}, [], {}


def _devops(client, _start, end):
    settings, _ = configuration("azure-devops")
    org = settings["organization"]
    if not org:
        raise Unconfigured
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,79}", org):
        raise ValueError("Invalid Azure DevOps organization name.")
    token = service_token(DEVOPS_AUDIENCE)
    url = f"https://vsaex.dev.azure.com/{org}/_apis/userentitlements"
    counts = defaultdict(lambda: {"assigned": 0, "active": 0, "unknown_activity": 0})
    seen = set()
    for page in get_pages(client, url, {"api-version": "7.1"}, {"Authorization": f"Bearer {token}"},
                          cursor_key="continuationToken", request_key="continuationToken", flag=None):
        for user in page["items"]:
            if user["id"] in seen:
                continue
            seen.add(user["id"])
            plan = user["accessLevel"]
            if str(plan.get("status", "")).casefold() in {"disabled", "expired", "pending"}:
                continue
            level = plan.get("accountLicenseType") or plan.get("licenseDisplayName") or "Unknown"
            row = counts[level]
            row["name"] = plan.get("licenseDisplayName") or level
            row["assigned"] += 1
            accessed = user.get("lastAccessedDate", "")[:10]
            if not accessed or accessed.startswith("0001-"):
                row["unknown_activity"] += 1
            elif end - timedelta(days=30) <= date.fromisoformat(accessed) <= end:
                row["active"] += 1
    seats = [{**row, "key": f"azure-devops:{org.lower()}:{level}", "enabled": None, "activity_through": end.isoformat(),
              "active": row["active"] if row["unknown_activity"] == 0 else None}
             for level, row in sorted(counts.items())]
    return {"seats": seats, "activity_status": "current"}, [], {}


def _openai(client, start, end):
    settings, _ = configuration("openai")
    if not settings["admin_key"]:
        raise Unconfigured
    connector = OpenAICostConnector(settings["admin_key"], client)
    charges = connector.normalize(connector.fetch(start, end))
    params = {"start_time": int(datetime.combine(start, time(), timezone.utc).timestamp()),
              "end_time": int(datetime.combine(end, time(), timezone.utc).timestamp()), "bucket_width": "1d",
              "limit": 31, "group_by": "project_id"}
    usage = defaultdict(int)
    for page in get_pages(client, "https://api.openai.com/v1/organization/usage/completions", params,
                          {"Authorization": f"Bearer {connector.admin_key}"}):
        for bucket in page["data"]:
            day = datetime.fromtimestamp(bucket["start_time"], timezone.utc).date()
            for row in bucket["results"]:
                usage[day, row.get("project_id") or "organization"] += row["input_tokens"] + row["output_tokens"]
    return _usage_summary(start, end, usage, "Completions"), charges, usage


def _claude(client, start, end):
    settings, _ = configuration("claude")
    key = settings["analytics_key"]
    if not key:
        raise Unconfigured
    headers = {"x-api-key": key, "anthropic-version": "2026-10-21", "anthropic-beta": "analytics-usage-cost-2026-08-24"}
    params = {"starting_at": f"{start}T00:00:00Z", "ending_at": f"{end}T00:00:00Z", "time_bucket_width": "1d",
              "group_by[]": "workspace_id", "limit": 1000}
    usage = defaultdict(int)
    charges = defaultdict(Decimal)
    for metric in ("usage", "cost"):
        for page in get_pages(client, f"https://api.anthropic.com/v1/organizations/analytics/{metric}", params, headers):
            for row in page["data"]:
                scope = (row.get("group") or {}).get("workspace_id") or "organization"
                day = date.fromisoformat(row["starting_at"][:10])
                if metric == "usage":
                    usage[day, scope] += row["usage"]["total_tokens"]
                else:
                    item = row["cost"]
                    charges[day, scope, item["currency"]] += Decimal(item["amount"]) / 100
    records = [ChargeInput(provider="Claude", source_key="claude:" + sha256(f"{day}:{scope}:{currency}".encode()).hexdigest(),
                           usage_date=day, amount=amount, currency=currency, resource_external_id=scope)
               for (day, scope, currency), amount in charges.items()]
    return _usage_summary(start, end, usage, "Organization analytics"), records, usage


def _usage_summary(start, end, usage, coverage):
    totals = Counter()
    for (_, scope), count in usage.items():
        totals[scope] += count
    return {"from": start.isoformat(), "through": (end - timedelta(days=1)).isoformat(), "coverage": coverage,
            "tokens": sum(totals.values()), "usage": [{"scope": scope, "tokens": count} for scope, count in totals.most_common(100)]}


def _persist_usage(db, name, usage):
    provider = db.scalar(select(Provider).where(Provider.name == name))
    if provider is None:
        provider = Provider(name=name)
        db.add(provider)
        db.flush()
    by_scope = defaultdict(dict)
    for (day, scope), amount in usage.items():
        by_scope[scope][day] = amount
    for scope, values in by_scope.items():
        resource = db.scalar(select(Resource).where(Resource.provider_id == provider.id, Resource.external_id == scope))
        if resource is None:
            resource = Resource(provider_id=provider.id, external_id=scope, name=scope, kind="software")
            db.add(resource)
            db.flush()
        stored = {row.usage_date: row for row in db.scalars(select(UsageDaily).where(
            UsageDaily.resource_id == resource.id, UsageDaily.metric == "tokens", UsageDaily.usage_date.in_(values)))}
        for day, amount in values.items():
            if day in stored:
                stored[day].quantity = amount
            else:
                db.add(UsageDaily(resource_id=resource.id, usage_date=day, metric="tokens", quantity=amount, unit="tokens"))


def _remove_invoiced_scopes(db, name, start, end, charges):
    invoices = set(tuple(row) for row in db.execute(
        select(ChargeLine.usage_date, ChargeLine.currency, Resource.external_id, Subscription.external_account_id)
        .select_from(ChargeLine).join(Provider, ChargeLine.provider_id == Provider.id).outerjoin(Resource, Resource.id == ChargeLine.resource_id)
        .outerjoin(Subscription, Subscription.id == ChargeLine.subscription_id).where(
            Provider.name == name, ChargeLine.invoice_id.is_not(None), ChargeLine.charge_type == "usage",
            ChargeLine.usage_date >= start, ChargeLine.usage_date < end)))
    return [row for row in charges if (row.usage_date, row.currency, row.resource_external_id,
                                       row.subscription_external_id) not in invoices]


def refresh_software(end: date, *, only: str | None = None) -> dict[str, str]:
    statuses = {}
    start = end - timedelta(days=30)
    for source, fetch in (("microsoft365", _microsoft), ("azure-devops", _devops), ("openai", _openai), ("claude", _claude)):
        if only and source != only:
            continue
        with exclusive_job("sync-" + source) as acquired:
            if not acquired:
                statuses[source] = "running"
                continue
            try:
                with httpx.Client(timeout=30) as client:
                    evidence, charges, usage = fetch(client, start, end)
                status = "partial" if evidence.get("activity_status", "current") != "current" else "current"
            except Unconfigured:
                status = "not_configured"
            except httpx.HTTPStatusError as exc:
                status = {401: "access_denied", 403: "access_denied", 429: "rate_limited"}.get(exc.response.status_code, "failed")
            except IntegrationSettingsError:
                status = "settings_unavailable"
            except (AzureIdentityError, httpx.HTTPError, KeyError, TypeError, ValueError, ArithmeticError):
                status = "failed"
            with exclusive_job("invoice-reconciliation") as can_publish:
                if not can_publish:
                    statuses[source] = "awaiting_sync"
                    continue
                with SessionLocal.begin() as db:
                    now = utcnow()
                    snapshot = db.get(SourceSnapshot, source)
                    if snapshot is None:
                        snapshot = SourceSnapshot(source=source, evidence={})
                        db.add(snapshot)
                    snapshot.status, snapshot.checked_at = status, now
                    if status in {"current", "partial"}:
                        if charges or usage:
                            provider = SOURCES[source]
                            filtered = _remove_invoiced_scopes(db, provider, start, end, charges)
                            evidence["provisional_rows_excluded"] = len(charges) - len(filtered)
                            for index in range(0, len(filtered), 5000):
                                import_records(db, ImportInput(source=f"{source}-scheduled", records=filtered[index:index + 5000]), commit=False)
                            _persist_usage(db, provider, usage)
                        snapshot.succeeded_at, snapshot.evidence = now, evidence
                    statuses[source] = status
    return statuses
