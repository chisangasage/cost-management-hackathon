"""Source health, verified finance inputs, and scoped license evidence."""

import os
from datetime import date
from decimal import Decimal
from io import StringIO
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from backend.auth import Principal, current_user, require_integrations, require_operator, require_workspace
from backend.connectors.csv_costs import parse_cost_csv
from backend.connectors.software import SOURCES
from backend.database import DATA_MODE, get_db
from backend.ingest import import_records
from backend.models import ChargeLine, CreditPool, OperationState, Provider, RenewalDelivery, Resource, SourceSnapshot, Subscription, utcnow
from backend.operational import business_date, exclusive_job, state_record
from backend.predictive_scans import store
from backend.schemas import ImportInput
from backend.subscription_records import get_contract
from backend.teams_delivery import verified

router = APIRouter()


def _snapshot(row: SourceSnapshot | None, source: str, name: str) -> dict:
    status = row.status if row else "awaiting_sync"
    if row and status == "current" and row.succeeded_at and (business_date() - row.succeeded_at.date()).days > 2:
        status = "stale"
    return {"id": source, "name": name, "status": status, "checked_at": row.checked_at if row else None,
            "succeeded_at": row.succeeded_at if row else None, "evidence": row.evidence if row else {}}


@router.get("/integrations", dependencies=[Depends(require_workspace)])
def integrations(db: Session = Depends(get_db)):
    snapshots = {row.source: row for row in db.scalars(select(SourceSnapshot))}
    rows = [_snapshot(snapshots.get(key), key, name) for key, name in SOURCES.items()]
    with store.state() as state:
        scan = state.get("last_scan") or {}
    with state_record("daily-job") as job:
        return {"sources": rows, "azure": scan.get("subscriptions", []),
                "azure_billing": scan.get("billing_coverage", []), "job": dict(job),
                "teams": {"configured": bool(os.getenv("ZIG_TEAMS_RENEWAL_WORKFLOW_URL")), "enabled": verified()},
                "data_mode": DATA_MODE}


@router.post("/integrations/sync", status_code=202, dependencies=[Depends(require_integrations)])
def request_sync():
    with state_record("daily-job", update=True) as state:
        if state.get("status") not in {"queued", "running"}:
            state.update(status="queued", requested_at=utcnow().isoformat(), manual=True)
        return state


@router.get("/integrations/licenses", dependencies=[Depends(require_workspace)])
def license_snapshots(db: Session = Depends(get_db)):
    return [_snapshot(db.get(SourceSnapshot, key), key, SOURCES[key]) for key in ("microsoft365", "azure-devops")]


@router.get("/subscriptions/{record_id}/evidence")
def contract_evidence(record_id: int, db: Session = Depends(get_db), user: Principal = Depends(current_user)):
    record = get_contract(db, record_id, user)
    if not record.license_key:
        return {"license": None, "invoices": []}
    source = record.license_key.split(":", 1)[0]
    snapshot = db.get(SourceSnapshot, source) if source in {"microsoft365", "azure-devops"} else None
    evidence = _snapshot(snapshot, source, SOURCES.get(source, source))
    license_row = next((row for row in evidence["evidence"].get("seats", []) if row["key"] == record.license_key), None)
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
