"""Source health, verified finance inputs, and scoped license evidence."""

import os
from datetime import date, datetime
from decimal import Decimal
from io import StringIO
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from backend.auth import Principal, current_user, require_integrations, require_operator, require_workspace
from backend.connectors.csv_costs import parse_cost_csv
from backend.connectors.software import SOURCES, refresh_software
from backend.database import DATA_MODE, get_db
from backend.ingest import import_records
from backend.integration_settings import (
    ENTRA_FIELDS, IntegrationSettingsError, configuration, enable_teams, record_teams_test, save_configuration,
)
from backend.microsoft365 import SYNC_KIND, sync_now as sync_microsoft365
from backend.directory import run_payload
from backend.models import ChargeLine, CreditPool, OperationState, Provider, RenewalDelivery, Resource, SourceSnapshot, Subscription, utcnow
from backend.operational import business_date, exclusive_job, state_record
from backend.predictive_scans import store
from backend.schemas import ImportInput
from backend.subscription_records import get_contract
from backend.teams_delivery import deliver_renewals, verified

router = APIRouter()
Connection = Literal["microsoft365", "azure-devops", "openai", "claude", "teams"]


def _snapshot(row: SourceSnapshot | None, source: str, name: str) -> dict:
    status = row.status if row else "awaiting_sync"
    if row and status == "current" and row.succeeded_at and (business_date() - row.succeeded_at.date()).days > 2:
        status = "stale"
    return {"id": source, "name": name, "status": status, "checked_at": row.checked_at if row else None,
            "succeeded_at": row.succeeded_at if row else None, "evidence": dict(row.evidence or {}) if row else {}}


def connection_status(db: Session, source: Connection, snapshot: SourceSnapshot | None = None) -> dict:
    if source == "teams":
        name = "Microsoft Teams"
    else:
        name = SOURCES[source]
    result = _snapshot(snapshot, source, name)
    try:
        settings, record = configuration(source, db)
    except IntegrationSettingsError:
        return {**result, "status": "settings_unavailable", "configured": False,
                "saved": True, "message": "The workspace could not unlock saved connection settings."}
    configured = bool(settings["workflow_url"]) if source == "teams" else all(settings.values())
    result.update(configured=configured, saved=bool(record.get("encrypted")),
                  fields_set=[name for name, value in settings.items() if value], message=None)
    if source in {"azure-devops", "teams"}:
        result["identity_configured"] = all(os.getenv(key) for key in ENTRA_FIELDS.values())
    if source == "teams":
        enabled = configured and verified(db)
        result.update(enabled=enabled, test_status=record.get("test_status"), checked_at=record.get("tested_at"),
                      delivery_verified=bool(record.get("verified_at")),
                      status="enabled" if enabled else "verified" if record.get("verified_at") else
                      "awaiting_verification" if configured else "not_configured")
        return result
    if source == "microsoft365":
        graph = run_payload(db, SYNC_KIND)
        last_success = graph["last_success_at"]
        if last_success:
            result["succeeded_at"] = datetime.fromisoformat(last_success)
            result["evidence"] = {**result["evidence"], **(graph["detail"] or {})}
        if graph["last_attempt_at"]:
            result["checked_at"] = datetime.fromisoformat(graph["last_attempt_at"])
            if graph["last_error"]:
                result.update(status="failed", message=graph["last_error"])
            elif last_success:
                result["status"] = "partial" if (graph["detail"] or {}).get("warnings") else "current"
    if not configured:
        result["status"] = "not_configured"
    elif record.get("updated_at") and (not result["checked_at"] or
             result["checked_at"].replace(tzinfo=utcnow().tzinfo) < datetime.fromisoformat(record["updated_at"])):
        result["status"] = "ready_to_sync"
    elif result["succeeded_at"] and result["status"] == "current" and (business_date() - result["succeeded_at"].date()).days > 2:
        result["status"] = "stale"
    if not result["message"]:
        result["message"] = {
            "access_denied": "The provider refused access. Check the credential and its permissions.",
            "rate_limited": "The provider limited requests. Try syncing again later.",
            "failed": "The provider sync failed. Check the settings and try again.",
        }.get(result["status"])
    return result


@router.get("/integrations", dependencies=[Depends(require_workspace)])
def integrations(db: Session = Depends(get_db)):
    snapshots = {row.source: row for row in db.scalars(select(SourceSnapshot))}
    rows = [connection_status(db, key, snapshots.get(key)) for key in SOURCES]
    teams = connection_status(db, "teams")
    with store.state() as state:
        scan = state.get("last_scan") or {}
    with state_record("daily-job") as job:
        return {"sources": rows, "azure": scan.get("subscriptions", []),
                "azure_billing": scan.get("billing_coverage", []), "job": dict(job),
                "teams": teams,
                "worker_enabled": os.getenv("ZIG_EXTERNAL_WORKER") == "1",
                "data_mode": DATA_MODE}


@router.put("/integrations/connections/{source}")
async def save_connection(source: Connection, request: Request, db: Session = Depends(get_db),
                          user: Principal = Depends(require_integrations)):
    try:
        body = await request.body()
        if len(body) > 24000:
            raise IntegrationSettingsError("Connection settings are too large.")
        payload = await request.json()
        if not isinstance(payload, dict) or any(not isinstance(value, str) for value in payload.values()):
            raise IntegrationSettingsError("Enter valid connection settings.")
        save_configuration(source, payload, user.id)
    except ValueError as exc:
        message = str(exc) if isinstance(exc, IntegrationSettingsError) else "Enter valid connection settings."
        raise HTTPException(422, message) from None
    return connection_status(db, source, db.get(SourceSnapshot, source))


@router.post("/integrations/connections/{source}/sync", dependencies=[Depends(require_integrations)])
def sync_connection(source: Connection, db: Session = Depends(get_db)):
    if source == "teams":
        raise HTTPException(422, "Use Send test for Microsoft Teams.")
    row = connection_status(db, source, db.get(SourceSnapshot, source))
    if not row["configured"]:
        raise HTTPException(409, "Set up the connection before syncing.")
    if source == "microsoft365":
        sync_microsoft365(db)
    else:
        status = refresh_software(business_date(), only=source).get(source)
        if status in {"running", "awaiting_sync"}:
            raise HTTPException(409, "Another refresh is running. Try again in a moment.")
    db.expire_all()
    return connection_status(db, source, db.get(SourceSnapshot, source))


@router.post("/integrations/connections/teams/test", dependencies=[Depends(require_integrations)])
def test_teams_connection(db: Session = Depends(get_db)):
    settings, record = configuration("teams", db)
    revision = record.get("updated_at")
    if not revision or not settings.get("finance_recipient"):
        raise HTTPException(409, "Save the workflow URL and Finance recipient first.")
    result = deliver_renewals(business_date(), destination_override=settings["finance_recipient"],
                              workflow_override=settings["workflow_url"])
    if result["status"] != "already_running":
        record_teams_test(revision, result["status"])
    db.expire_all()
    return {"status": result["status"], "connection": connection_status(db, "teams")}


class TeamsDelivery(BaseModel):
    enabled: bool


@router.put("/integrations/connections/teams/delivery", dependencies=[Depends(require_integrations)])
def update_teams_delivery(payload: TeamsDelivery, db: Session = Depends(get_db)):
    try:
        enable_teams(payload.enabled)
    except IntegrationSettingsError as exc:
        raise HTTPException(409, str(exc)) from None
    return connection_status(db, "teams")


@router.post("/integrations/sync", status_code=202, dependencies=[Depends(require_integrations)])
def request_sync():
    with state_record("daily-job", update=True) as state:
        if state.get("status") not in {"queued", "running"}:
            state.update(status="queued", requested_at=utcnow().isoformat(), manual=True)
        return state


@router.get("/integrations/licenses", dependencies=[Depends(require_workspace)])
def license_snapshots(db: Session = Depends(get_db)):
    microsoft = connection_status(db, "microsoft365", db.get(SourceSnapshot, "microsoft365"))
    if microsoft["succeeded_at"] and not microsoft["evidence"].get("seats"):
        records = db.scalars(select(Subscription).where(Subscription.source == "m365", Subscription.license_key.is_not(None))
                             .order_by(Subscription.name))
        microsoft["evidence"]["seats"] = [_synced_seat(record) for record in records]
    return [microsoft, connection_status(db, "azure-devops", db.get(SourceSnapshot, "azure-devops"))]


def _synced_seat(record: Subscription) -> dict:
    return {"key": record.license_key, "name": record.name, "enabled": record.seats, "assigned": record.seats_assigned or 0,
            "active": None, "activity_through": None}


@router.get("/subscriptions/{record_id}/evidence")
def contract_evidence(record_id: int, db: Session = Depends(get_db), user: Principal = Depends(current_user)):
    record = get_contract(db, record_id, user)
    if not record.license_key:
        return {"license": None, "invoices": []}
    source = record.license_key.split(":", 1)[0]
    snapshot = db.get(SourceSnapshot, source) if source in {"microsoft365", "azure-devops"} else None
    evidence = connection_status(db, source, snapshot) if source in {"microsoft365", "azure-devops"} else _snapshot(snapshot, source, source)
    license_row = next((row for row in evidence["evidence"].get("seats", []) if row["key"] == record.license_key), None)
    if not license_row and record.source == "m365" and evidence["succeeded_at"]:
        license_row = _synced_seat(record)
    rows = db.execute(select(ChargeLine.invoice_id, ChargeLine.usage_date, ChargeLine.currency, ChargeLine.amount)
                      .join(Resource, Resource.id == ChargeLine.resource_id)
                      .where(Resource.external_id == record.license_key, ChargeLine.invoice_id.is_not(None))
                      .order_by(ChargeLine.usage_date.desc()).limit(100)).all()
    return {"license": license_row, "license_status": evidence["status"], "as_of": evidence["succeeded_at"],
            "invoices": [{"id": invoice, "date": day, "currency": currency, "amount": amount}
                         for invoice, day, currency, amount in rows]}


class CreditInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    provider: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=160)
    remaining: Decimal = Field(ge=0, max_digits=20, decimal_places=4)
    unit: str = Field(min_length=1, max_length=40)
    balance_as_of: date
    usage_metric: str | None = Field(default=None, max_length=80)
    resource_external_id: str | None = Field(default=None, max_length=2048)
    source: str = Field(min_length=1, max_length=160)


@router.put("/credits/balance")
def verify_balance(payload: CreditInput, db: Session = Depends(get_db), user: Principal = Depends(require_operator)):
    if payload.balance_as_of > business_date():
        raise HTTPException(422, "Use a balance date from today or earlier.")
    if not payload.usage_metric and (len(payload.unit) != 3 or not payload.unit.isalpha()):
        raise HTTPException(422, "A quota balance requires a matching consumption metric.")
    with exclusive_job("credit:" + payload.provider.casefold()) as acquired:
        if not acquired:
            raise HTTPException(409, "Another balance update is running.")
        provider = db.scalar(select(Provider).where(Provider.name == payload.provider))
        if provider is None:
            provider = Provider(name=payload.provider)
            db.add(provider)
            db.flush()
        pool = db.scalar(select(CreditPool).where(CreditPool.provider_id == provider.id, CreditPool.name == payload.name).with_for_update())
        if pool is None:
            pool = CreditPool(provider_id=provider.id)
            db.add(pool)
        elif pool.balance_as_of > payload.balance_as_of:
            raise HTTPException(409, "A more recent verified balance already exists.")
        for key, value in payload.model_dump(exclude={"provider"}).items():
            setattr(pool, key, value)
        if not pool.usage_metric:
            pool.unit = pool.unit.upper()
        pool.updated_at = utcnow()
        db.flush()
        db.add(OperationState(key=f"credit:{pool.id}:{utcnow().timestamp()}",
                              payload={"actor_id": user.id, "evidence": payload.model_dump(mode="json")}))
        db.commit()
        return {"id": pool.id}


class InvoiceImport(BaseModel):
    csv: str = Field(min_length=1, max_length=2_000_000)
    preview: bool = True
    reconcile: bool = False


@router.post("/integrations/invoices")
def import_invoices(payload: InvoiceImport, db: Session = Depends(get_db), user: Principal = Depends(require_integrations)):
    try:
        rows = parse_cost_csv(StringIO(payload.csv.lstrip("\ufeff")), strict=True)
        invoice = ImportInput(source="verified-invoice", records=rows)
    except (ValidationError, ValueError) as exc:
        raise HTTPException(422, str(exc).splitlines()[0]) from None
    if any(row.provider.casefold() == "azure" for row in rows):
        raise HTTPException(422, "Azure cost exports require the Azure billing reconciliation workflow.")
    keys = {(row.provider, row.source_key) for row in rows}
    if len(keys) != len(rows):
        raise HTTPException(422, "Each invoice row must have a unique source key per provider.")
    with exclusive_job("invoice-reconciliation") as acquired:
        if not acquired:
            raise HTTPException(409, "A billing reconciliation is already running.")
        provider_names = {row.provider for row in rows}
        dates = {row.usage_date for row in rows}
        stored = db.execute(select(Provider.name, ChargeLine, Resource.external_id, Subscription.external_account_id)
                            .join(ChargeLine, ChargeLine.provider_id == Provider.id)
                            .outerjoin(Resource, Resource.id == ChargeLine.resource_id)
                            .outerjoin(Subscription, Subscription.id == ChargeLine.subscription_id)
                            .where(Provider.name.in_(provider_names), ChargeLine.usage_date.in_(dates))).all()
        grains = {(row.provider, row.usage_date, row.currency, row.charge_type,
                   row.resource_external_id, row.subscription_external_id) for row in rows}
        usage_overlap, invoice_overlap = [], []
        for name, line, resource, account in stored:
            if (name, line.usage_date, line.currency, line.charge_type, resource, account) in grains and (name, line.source_key) not in keys:
                (invoice_overlap if line.invoice_id else usage_overlap).append(line)
        summary = {"rows": len(rows), "provisional_overlap": len(usage_overlap), "invoice_overlap": len(invoice_overlap)}
        if payload.preview:
            return summary
        if invoice_overlap or (usage_overlap and not payload.reconcile):
            raise HTTPException(409, "Resolve the overlapping charge rows in the preview before publishing.")
        replaced = [{"source_key": row.source_key, "amount": str(row.amount)} for row in usage_overlap]
        if replaced:
            db.execute(delete(ChargeLine).where(ChargeLine.id.in_([row.id for row in usage_overlap])))
        report = import_records(db, invoice, commit=False)
        db.add(OperationState(key=f"invoice:{report['run_id']}", payload={"actor": user.id, "replaced": replaced}))
        db.commit()
        return {**summary, **report}


@router.get("/renewals/delivery")
def delivery_history(db: Session = Depends(get_db), user: Principal = Depends(current_user)):
    query = select(RenewalDelivery).join(Subscription).order_by(RenewalDelivery.updated_at.desc()).limit(100)
    if "workspace" not in user.scopes:
        if "owned" not in user.scopes or not user.entra_subject:
            return []
        query = query.where(Subscription.owner_subject == user.entra_subject, RenewalDelivery.stage == "owner",
                            RenewalDelivery.recipient == user.entra_subject)
    return [{"id": row.id, "subscription_id": row.subscription_id, "stage": row.stage, "status": row.status,
             "updated_at": row.updated_at, "attempts": row.attempts} for row in db.scalars(query)]


@router.put("/renewals/delivery/{delivery_id}/retry", dependencies=[Depends(require_integrations)])
def retry_delivery(delivery_id: str, db: Session = Depends(get_db)):
    delivery = db.get(RenewalDelivery, delivery_id, with_for_update=True)
    if delivery is None:
        raise HTTPException(404, "Delivery was not found.")
    if delivery.status != "failed":
        raise HTTPException(409, "Only confirmed failed attempts can be retried.")
    delivery.status, delivery.updated_at = "retry", utcnow()
    delivery.attempts = [*delivery.attempts, {"status": "retry", "at": utcnow().isoformat()}]
    db.commit()
    return {"status": delivery.status}


@router.get("/reports/{period}", dependencies=[Depends(require_workspace)])
def latest_report(period: Literal["daily", "weekly", "monthly"]):
    with state_record("management-reports") as reports:
        if period not in reports:
            raise HTTPException(404, "This report becomes available after the daily refresh.")
        return reports[period]
