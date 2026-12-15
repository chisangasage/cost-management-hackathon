"""Microsoft 365 license plans from Microsoft Graph, kept as subscription records.

Each purchased plan (SKU) becomes one row in the subscription register. Graph supplies seats,
assignments, lifecycle state and the next renewal date; it never supplies prices. A price typed
into the register wins, then a list price from LIST_PRICES. Owner, department, category and
reminder settings stay under the register's control and are never overwritten by a sync.

Graph application permissions (admin consent): Organization.Read.All (subscribedSkus),
LicenseAssignment.Read.All (directory/subscriptions) and User.Read.All (seat holders).
"""

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager, suppress
from datetime import date, datetime, timedelta
from decimal import Decimal

import httpx
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from backend.connectors.azure_identity import AzureIdentityError, _credentials
from backend.directory import is_due, record_run, run_payload, sync_directory
from backend.database import DATA_MODE, SessionLocal, get_db
from backend.models import Provider, Subscription, SubscriptionEvent, SubscriptionSeat, utcnow
from backend.recurring_charges import rebuild_all, rebuild_charges
from backend.renewals import enqueue_renewals
from backend.subscription_records import (
    LAPSING_STATES, billing_amount, contracts, get_contract, renewal_status, require_edit, unassigned_seats,
)

logger = logging.getLogger(__name__)
GRAPH = "https://graph.microsoft.com/v1.0"
PROVIDER = "Microsoft 365"
SOURCE = "m365"

# USD per user per month, annual commitment, Microsoft's published list prices. These are a
# fallback only: contract discounts and monthly-commitment uplifts are not reflected.
LIST_PRICES: dict[str, tuple[str, Decimal]] = {
    "O365_BUSINESS_ESSENTIALS": ("Microsoft 365 Business Basic", Decimal("6.00")),
    "O365_BUSINESS_PREMIUM": ("Microsoft 365 Business Standard", Decimal("12.50")),
    "SPB": ("Microsoft 365 Business Premium", Decimal("22.00")),
    "O365_BUSINESS": ("Microsoft 365 Apps for business", Decimal("8.25")),
    "OFFICESUBSCRIPTION": ("Microsoft 365 Apps for enterprise", Decimal("12.00")),
    "SPE_E3": ("Microsoft 365 E3", Decimal("36.00")),
    "SPE_E5": ("Microsoft 365 E5", Decimal("57.00")),
    "STANDARDPACK": ("Office 365 E1", Decimal("10.00")),
    "ENTERPRISEPACK": ("Office 365 E3", Decimal("23.00")),
    "ENTERPRISEPREMIUM": ("Office 365 E5", Decimal("38.00")),
    "EXCHANGESTANDARD": ("Exchange Online (Plan 1)", Decimal("4.00")),
    "EXCHANGEENTERPRISE": ("Exchange Online (Plan 2)", Decimal("8.00")),
    "Microsoft_365_Copilot": ("Microsoft 365 Copilot", Decimal("30.00")),
    "Microsoft_Teams_Premium": ("Teams Premium", Decimal("10.00")),
    "Microsoft_Teams_EEA_New": ("Microsoft Teams EEA", Decimal("5.25")),
    "TEAMS_ESSENTIALS_AAD": ("Microsoft Teams Essentials", Decimal("4.00")),
    "POWER_BI_PRO": ("Power BI Pro", Decimal("14.00")),
    "PBI_PREMIUM_PER_USER": ("Power BI Premium Per User", Decimal("24.00")),
    "POWERAPPS_PER_USER": ("Power Apps Premium", Decimal("20.00")),
    "POWERAUTOMATE_ATTENDED_RPA": ("Power Automate Premium", Decimal("15.00")),
    "VISIOCLIENT": ("Visio Plan 2", Decimal("15.00")),
    "PROJECTPROFESSIONAL": ("Project Plan 3", Decimal("30.00")),
    "AAD_PREMIUM": ("Microsoft Entra ID P1", Decimal("6.00")),
    "AAD_PREMIUM_P2": ("Microsoft Entra ID P2", Decimal("9.00")),
    "EMS": ("Enterprise Mobility + Security E3", Decimal("10.60")),
    "INTUNE_A": ("Microsoft Intune Plan 1", Decimal("8.00")),
    "Microsoft_Intune_Suite": ("Microsoft Intune Suite", Decimal("10.00")),
    "Microsoft_Entra_Suite": ("Microsoft Entra Suite", Decimal("12.00")),
    "MCOEV": ("Teams Phone Standard", Decimal("10.00")),
    "MCOPSTN2": ("Teams Domestic and International Calling Plan", Decimal("24.00")),
    "ADV_COMMS": ("Advanced Communications", Decimal("12.00")),
    "MDATP_XPLAT": ("Microsoft Defender for Endpoint P2", Decimal("5.20")),
    "PROJECTPREMIUM": ("Project Plan 5", Decimal("55.00")),
    "Microsoft_Teams_Enterprise_New": ("Microsoft Teams Enterprise", Decimal("5.25")),
    "Microsoft_Teams_Rooms_Pro_without_Audio_Conferencing": ("Teams Rooms Pro (no Audio Conferencing)", Decimal("40.00")),
    "VIVA": ("Microsoft Viva Suite", Decimal("12.00")),
}

# Plans whose name is known but whose price varies too much by region or contract to guess.
KNOWN_NAMES = {
    "Microsoft_365_ Business_ Premium_(no Teams)": "Microsoft 365 Business Premium (no Teams)",
    "MICROSOFT_DRAGON_COPILOT_USCAN": "Microsoft Dragon Copilot",
}
BACKFILL_DAYS = 365  # Graph has today's seat counts only; older history would be invented

# Free, trial and self-service "viral" SKUs carry no charge and huge seat pools; they are noise here.
IGNORED_SKUS = {
    "FLOW_FREE", "POWER_BI_STANDARD", "POWERAPPS_VIRAL", "POWERAPPS_DEV", "DEVELOPERPACK_E5", "CCIBOTS_PRIVPREV_VIRAL",
    "Microsoft_Teams_Exploratory_Dept", "TEAMS_EXPLORATORY", "STREAM", "WINDOWS_STORE", "RIGHTSMANAGEMENT_ADHOC",
    "MCOPSTNC", "PHONESYSTEM_VIRTUALUSER", "Power_Pages_vTrial_for_Makers", "POWERAUTOMATE_VIRAL", "MICROSOFT_BUSINESS_CENTER",
}
STATUS_BY_STATE = {"Enabled": "active", "Warning": "active", "Suspended": "inactive", "LockedOut": "inactive", "Deleted": "cancelled"}

_token: dict = {"value": "", "expires": 0.0}
SYNC_KIND = "m365"
DAILY_KIND = "daily-tasks"
CHECK_EVERY_SECONDS = 10 * 60


class GraphError(RuntimeError):
    """A Graph problem that is safe to show in the workspace."""


def graph_configured() -> bool:
    return all(os.getenv(name) for name in ("MSAI_AZURE_TENANT_ID", "MSAI_AZURE_CLIENT_ID", "MSAI_AZURE_CLIENT_SECRET"))


def _graph_token() -> str:
    if _token["value"] and _token["expires"] > time.time() + 120:
        return _token["value"]
    try:
        credentials = _credentials()
    except AzureIdentityError as exc:
        raise GraphError(str(exc)) from None
    response = httpx.post(f"https://login.microsoftonline.com/{credentials.tenant_id}/oauth2/v2.0/token", timeout=30,
                          data={"grant_type": "client_credentials", "scope": "https://graph.microsoft.com/.default",
                                "client_id": credentials.client_id, "client_secret": credentials.client_secret})
    if response.status_code != 200:
        raise GraphError("Microsoft Entra refused the service principal's Graph token request.")
    payload = response.json()
    _token.update(value=payload["access_token"], expires=time.time() + int(payload.get("expires_in", 3600)))
    return _token["value"]


def _get_all(client: httpx.Client, url: str, params: dict | None = None, headers: dict | None = None) -> list[dict]:
    items, next_url = [], url
    while next_url:
        response = client.get(next_url, params=params if next_url == url else None, headers=headers)
        if response.status_code == 403:
            raise PermissionError(url.removeprefix(GRAPH))
        if response.status_code >= 400:
            raise GraphError(f"Microsoft Graph returned HTTP {response.status_code} for {url.removeprefix(GRAPH)}.")
        body = response.json()
        items.extend(body.get("value", []))
        next_url = body.get("@odata.nextLink")
    return items


def _graph_date(value: str | None) -> date | None:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).date() if value else None


def fetch_tenant_licenses(client: httpx.Client) -> dict:
    """Read plans, their commercial lifecycle and who holds a seat in each."""
    try:
        skus = _get_all(client, f"{GRAPH}/subscribedSkus")
    except PermissionError:
        raise GraphError("Grant the service principal Organization.Read.All with admin consent to read license plans.") from None
    warnings = []
    try:
        commercial = _get_all(client, f"{GRAPH}/directory/subscriptions")
    except PermissionError:
        commercial = []
        warnings.append("Renewal dates need LicenseAssignment.Read.All; plans were synced without them.")
    holders: dict[str, list[dict]] = {}
    for sku in skus:
        if sku.get("skuPartNumber") in IGNORED_SKUS:
            continue
        try:
            holders[sku["skuId"]] = _get_all(
                client, f"{GRAPH}/users", headers={"ConsistencyLevel": "eventual"},
                params={"$filter": f"assignedLicenses/any(x:x/skuId eq {sku['skuId']})", "$count": "true",
                        "$select": "id,displayName,userPrincipalName,accountEnabled", "$top": "999"})
        except PermissionError:
            warnings.append("Seat holders need User.Read.All; plans were synced without them.")
            break
    return {"skus": skus, "commercial": commercial, "holders": holders, "warnings": warnings}


def apply_licenses(db: Session, data: dict, today: date) -> dict:
    provider = db.scalar(select(Provider).where(func.lower(Provider.name) == PROVIDER.lower()))
    if provider is None:
        provider = Provider(name=PROVIDER)
        db.add(provider)
        db.flush()
    lifecycle: dict[str, list[dict]] = {}
    for item in data["commercial"]:
        lifecycle.setdefault(item.get("skuId"), []).append(item)
    created = updated = 0
    seen = set()
    for sku in data["skus"]:
        part = sku.get("skuPartNumber") or sku["skuId"]
        prepaid = sku.get("prepaidUnits") or {}
        seats = sum(int(prepaid.get(key, 0)) for key in ("enabled", "warning", "suspended", "lockedOut"))
        if part in IGNORED_SKUS or sku.get("appliesTo") not in (None, "User") or seats >= 10000:
            continue
        seen.add(sku["skuId"])
        record = db.scalar(select(Subscription).where(Subscription.source == SOURCE, Subscription.external_ref == sku["skuId"]))
        is_new = record is None
        if is_new:
            record = Subscription(provider=provider, source=SOURCE, external_ref=sku["skuId"], category="Productivity",
                                  billing_cycle="monthly", pricing_basis="per_seat", cost_status="estimated",
                                  reminder_days=30, reviewed_at=today, price_source="none")
            db.add(record)
        name, list_price = LIST_PRICES.get(part, (KNOWN_NAMES.get(part, part.replace("_", " ").strip()), None))
        record.name = name
        if record.price_source != "manual":
            record.recurring_amount = list_price
            record.price_source = "list" if list_price is not None else "none"
            record.currency = "USD"
        state = sku.get("capabilityStatus")
        live = [item for item in lifecycle.get(sku["skuId"], []) if item.get("status") != "Deleted"]
        renewals = [_graph_date(item.get("nextLifecycleDateTime")) for item in live if item.get("nextLifecycleDateTime")]
        starts = [_graph_date(item.get("createdDateTime")) for item in live if item.get("createdDateTime")]
        before = (record.seats, record.seats_assigned, record.license_state, record.renewal_date)
        if is_new or state != record.license_state:  # a status set by hand stays until Microsoft's state changes
            record.status = STATUS_BY_STATE.get(state, record.status)
        record.seats = seats or None
        record.seats_assigned = int(sku.get("consumedUnits", 0))
        record.license_state = state
        if renewals:
            if record.renewal_date != min(renewals):
                record.renewal_decision = None
            record.renewal_date = min(renewals)
        if starts and record.start_date is None:
            record.start_date = max(min(starts), date.fromordinal(today.toordinal() - BACKFILL_DAYS))
        record.updated_at = utcnow()
        db.flush()
        if is_new:
            created += 1
            db.add(SubscriptionEvent(subscription_id=record.id, kind="created", actor="Microsoft Graph",
                                     details={"sku": part, "seats": record.seats, "assigned": record.seats_assigned}))
        elif before != (record.seats, record.seats_assigned, record.license_state, record.renewal_date):
            updated += 1
            db.add(SubscriptionEvent(subscription_id=record.id, kind="synced", actor="Microsoft Graph",
                                     details={"seats": record.seats, "assigned": record.seats_assigned,
                                              "state": state, "renewal_date": record.renewal_date.isoformat() if record.renewal_date else None}))
        if sku["skuId"] in data["holders"]:
            db.execute(delete(SubscriptionSeat).where(SubscriptionSeat.subscription_id == record.id))
            db.add_all(SubscriptionSeat(subscription_id=record.id, user_id=user["id"], display_name=user.get("displayName"),
                                        user_principal_name=user.get("userPrincipalName"), account_enabled=user.get("accountEnabled"))
                       for user in data["holders"][sku["skuId"]])
        rebuild_charges(db, record, today)
    for record in db.scalars(select(Subscription).where(Subscription.source == SOURCE, Subscription.status == "active")):
        if record.external_ref in seen:
            continue
        if record.external_ref in {sku["skuId"] for sku in data["skus"]}:
            record.status = "archived"  # still in the tenant, but a free or ignored plan
        else:
            record.status, record.license_state = "cancelled", "Deleted"  # plan no longer in the tenant
        record.updated_at = utcnow()
        rebuild_charges(db, record, today)
    enqueue_renewals(db, today)
    db.commit()
    return {"plans": len(seen), "created": created, "updated": updated, "warnings": data["warnings"]}


def sync_microsoft365(db: Session, today: date | None = None) -> dict:
    """Sync plans, seats and the people directory, and record the run either way."""
    if not graph_configured():
        raise GraphError("Microsoft 365 isn't connected. Add the service principal to the env file.")
    try:
        with httpx.Client(timeout=45, headers={"Authorization": f"Bearer {_graph_token()}"}) as client:
            data = fetch_tenant_licenses(client)
            result = apply_licenses(db, data, today or date.today())
            try:
                result["people"] = sync_directory(db, client)
            except PermissionError:
                result["warnings"].append("Owner suggestions need User.Read.All.")
    except (GraphError, httpx.HTTPError) as exc:
        db.rollback()
        message = str(exc) if isinstance(exc, GraphError) else "Microsoft Graph could not be reached."
        record_run(db, SYNC_KIND, error=message)
        raise GraphError(message) from None
    record_run(db, SYNC_KIND, detail=result)
    return result


def renewal_alerts(db: Session, today: date) -> list[dict]:
    """Renewals due, lapsing Microsoft plans and unused seats worth cutting before renewal."""
    from backend.renewal_advisor import latest_advice, payload, summary_line
    items, advice = [], latest_advice(db)
    for record in contracts(db):
        status = renewal_status(record, today)
        amount = billing_amount(record)
        cost = f" ({record.currency} {amount:,.2f} per {'year' if record.billing_cycle == 'annual' else 'month'})" if amount else ""
        if status in {"due", "overdue"}:
            days = (record.renewal_date - today).days
            when = f"renews in {days} days" if days >= 0 else f"renewal is {-days} days overdue"
            items.append({"id": f"renewal-{record.id}-{record.renewal_date}", "severity": "warning" if days < 0 else "info",
                          "title": f"{record.provider.name} {record.name}", "detail": f"{when}{cost}. Owner: {record.owner or 'unassigned'}."
                          + (f" {summary_line(payload(advice[record.id]))}" if record.id in advice else "")})
            unused = unassigned_seats(record)
            if unused and record.recurring_amount:
                items.append({"id": f"seats-{record.id}-{record.renewal_date}", "severity": "info",
                              "title": f"{record.name}: {unused} unused seats",
                              "detail": f"Reduce before {record.renewal_date:%d %b} to save {record.currency} {unused * record.recurring_amount:,.2f} per month."})
        if record.license_state in LAPSING_STATES:
            items.append({"id": f"license-{record.id}-{record.license_state}-{today:%Y-%m}", "severity": "warning",
                          "title": f"{record.name} is {record.license_state}",
                          "detail": "Microsoft has flagged this plan as lapsing. Renew it or remove its users."})
    return items


def notify_teams(db: Session, today: date) -> dict:
    """Send new renewal alerts to the renewals channel. Deliberately separate from the prod alerts webhook."""
    webhook = os.getenv("ZIG_RENEWALS_TEAMS_WEBHOOK_URL")
    if not webhook:
        return {"configured": False, "accepted_alerts": 0}
    from backend.daily_job import send_teams_alerts  # imported late: daily_job imports the renewals module
    result = send_teams_alerts(db, renewal_alerts(db, today), webhook, os.getenv("ZIG_RENEWALS_TEAMS_DESTINATION", "Renewals"))
    return {"configured": True, **result}


def run_daily_tasks(force: bool = False) -> dict:
    """Runs when a day has passed since the last success, so restarts don't trigger extra syncs."""
    today = date.today()
    result: dict = {}
    with SessionLocal() as db:
        if not force and not is_due(db, DAILY_KIND, timedelta(hours=24)):
            return {"skipped": True}
        if DATA_MODE == "live" and graph_configured():
            try:
                result["m365"] = sync_microsoft365(db, today)
            except GraphError as exc:
                result["m365"] = {"error": str(exc)}
        if DATA_MODE == "live":
            from backend.azure_sync import sync_azure
            result["azure"] = sync_azure(db, today)
        result["recurring_charges"] = rebuild_all(db, today)
        result["reminders"] = enqueue_renewals(db, today)
        from backend.renewal_advisor import advise_due
        result["advice"] = advise_due(db, today)
        db.commit()
        try:
            result["teams"] = notify_teams(db, today)
        except (RuntimeError, ValueError) as exc:
            result["teams"] = {"error": str(exc)}
        record_run(db, DAILY_KIND, detail={"recurring_charges": result["recurring_charges"]})
    return result


async def _scheduler():
    await asyncio.sleep(5)
    while True:
        try:
            result = await asyncio.to_thread(run_daily_tasks)
            if not result.get("skipped"):
                logger.info("Daily subscription tasks: %s", result)
        except Exception:
            logger.exception("Daily subscription tasks failed")
        await asyncio.sleep(CHECK_EVERY_SECONDS)


@asynccontextmanager
async def _lifespan(_app):
    worker = asyncio.create_task(_scheduler())
    try:
        yield
    finally:
        worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker


router = APIRouter(tags=["microsoft 365"], lifespan=_lifespan)


@router.get("/m365/status")
def status(db: Session = Depends(get_db)):
    return {"available": DATA_MODE == "live" and graph_configured(), "sync": run_payload(db, SYNC_KIND),
            "next_sync_hours": 24, "teams_configured": bool(os.getenv("ZIG_RENEWALS_TEAMS_WEBHOOK_URL"))}


@router.post("/m365/sync", dependencies=[Depends(require_edit)])
def sync_now(db: Session = Depends(get_db)):
    if DATA_MODE != "live":
        raise HTTPException(409, "Microsoft 365 isn't connected to sample data.")
    try:
        return sync_microsoft365(db)
    except GraphError as exc:
        raise HTTPException(502, str(exc)) from None


@router.post("/renewals/notify", dependencies=[Depends(require_edit)])
def send_now(db: Session = Depends(get_db)):
    try:
        return notify_teams(db, date.today())
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(502, str(exc)) from None


@router.get("/subscriptions/{record_id}/seats")
def seats(record_id: int, db: Session = Depends(get_db)):
    get_contract(db, record_id)
    rows = db.scalars(select(SubscriptionSeat).where(SubscriptionSeat.subscription_id == record_id)
                      .order_by(SubscriptionSeat.account_enabled, SubscriptionSeat.display_name))
    return [{"user_id": row.user_id, "display_name": row.display_name, "user_principal_name": row.user_principal_name,
             "account_enabled": row.account_enabled} for row in rows]
