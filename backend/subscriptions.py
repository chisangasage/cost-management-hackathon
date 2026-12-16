"""Subscription register and record maintenance routes."""

from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.auth import Principal, current_user
from backend.database import get_db
from backend.models import Provider, Subscription, utcnow
from backend.renewals import enqueue_renewals
from backend.schemas import SubscriptionInput, SubscriptionPatch
from backend.recurring_charges import rebuild_charges
from backend.subscription_records import contracts, disabled_holders, event, get_contract, require_edit, require_record_edit, serialize, snapshot

router = APIRouter()


def apply_input(db: Session, record: Subscription, payload: SubscriptionInput):
    provider = db.scalar(select(Provider).where(func.lower(Provider.name) == payload.provider.lower()).order_by(Provider.id))
    if provider is None:
        provider = Provider(name=payload.provider)
    values = payload.model_dump(exclude={"provider"})
    for field in ("owner_subject", "license_key", "start_date", "end_date"):
        if field not in payload.model_fields_set:
            values.pop(field)
    if values.get("owner_subject"):
        values["owner_subject"] = str(values["owner_subject"])
    values["currency"] = payload.currency.upper()
    if "owner" in values and values["owner"] != record.owner and "owner_subject" not in values:
        record.owner_subject = None
    if values["recurring_amount"] != record.recurring_amount:
        record.price_source = "manual"
    for field, value in values.items():
        setattr(record, field, value if value != "" else None)
    if record.start_date and record.end_date and record.end_date < record.start_date:
        raise HTTPException(422, "End date must be on or after the start date.")
    record.provider = provider
    record.updated_at = utcnow()


@router.get("/subscriptions")
def list_subscriptions(db: Session = Depends(get_db), user: Principal = Depends(current_user)):
    today = date.today()
    disabled = disabled_holders(db)
    return [serialize(record, today, disabled.get(record.id, 0)) for record in contracts(db, user)]


@router.post("/subscriptions", status_code=201, dependencies=[Depends(require_edit)])
def create_subscription(payload: SubscriptionInput, db: Session = Depends(get_db), user: Principal = Depends(current_user)):
    if "contracts" not in user.scopes:
        raise HTTPException(403, "Finance or App Admin permission is required to add a subscription.")
    missing = [label for label in ("owner", "category", "status") if getattr(payload, label) in (None, "")]
    if missing:
        raise HTTPException(422, f"Complete these fields: {', '.join(missing)}.")
    today = date.today()
    record = Subscription(reviewed_at=today)
    apply_input(db, record, payload)
    db.add(record)
    db.flush()
    db.add(event(record, "created", snapshot(record), user))
    db.flush()
    rebuild_charges(db, record, today)
    enqueue_renewals(db, today, [record])
    db.commit()
    return serialize(record, today, disabled_holders(db).get(record.id, 0))


@router.put("/subscriptions/{record_id}", dependencies=[Depends(require_edit)])
def update_subscription(record_id: int, payload: SubscriptionInput, db: Session = Depends(get_db), user: Principal = Depends(current_user)):
    today = date.today()
    record = get_contract(db, record_id, user, lock=True)
    require_record_edit(user, record)
    before = snapshot(record)
    if "contracts" not in user.scopes:
        allowed = {"renewal_date", "reminder_days", "category"}
        submitted = payload.model_dump(mode="json", exclude_unset=True)
        for field, value in submitted.items():
            if field in allowed:
                setattr(record, field, getattr(payload, field))
            elif value != before.get(field):
                raise HTTPException(403, "Finance must update ownership, license and billing details.")
        record.updated_at = utcnow()
    else:
        apply_input(db, record, payload)
    if before["renewal_date"] != (record.renewal_date.isoformat() if record.renewal_date else None):
        record.renewal_decision = None
    record.reviewed_at = today
    after = snapshot(record)
    changes = {field: {"from": old, "to": after[field]} for field, old in before.items() if old != after[field]}
    db.add(event(record, "updated" if changes else "reviewed", changes, user))
    db.flush()
    rebuild_charges(db, record, today)
    enqueue_renewals(db, today, [record])
    db.commit()
    return serialize(record, today, disabled_holders(db).get(record.id, 0))


@router.patch("/subscriptions/{record_id}", dependencies=[Depends(require_edit)])
def patch_subscription(record_id: int, payload: SubscriptionPatch, db: Session = Depends(get_db),
                       user: Principal = Depends(current_user)):
    record = get_contract(db, record_id, user, lock=True)
    require_record_edit(user, record)
    values = payload.model_dump(exclude_unset=True)
    if "contracts" not in user.scopes and values.keys() - {"renewal_date", "reminder_days", "category"}:
        raise HTTPException(403, "Finance must update ownership, license and billing details.")
    if any(values.get(field, True) is None for field in ("reminder_days", "cost_status")):
        raise HTTPException(422, "Reminder days and cost status require a value.")
    start, end = values.get("start_date", record.start_date), values.get("end_date", record.end_date)
    if start and end and end < start:
        raise HTTPException(422, "End date must be on or after the start date.")
    before = snapshot(record)
    if "owner" in values and values["owner"] != record.owner and "owner_subject" not in values:
        values["owner_subject"] = None
    if values.get("owner_subject"):
        values["owner_subject"] = str(values["owner_subject"])
    if "recurring_amount" in values and values["recurring_amount"] != record.recurring_amount:
        record.price_source = "manual"
    if "renewal_date" in values and values["renewal_date"] != record.renewal_date:
        record.renewal_decision = None
    for field, value in values.items():
        setattr(record, field, value if value != "" else None)
    after = snapshot(record)
    changes = {field: {"from": old, "to": after[field]} for field, old in before.items() if old != after[field]}
    if changes:
        record.updated_at = utcnow()
        db.add(event(record, "updated", changes, user))
        db.flush()
        rebuild_charges(db, record, date.today())
        enqueue_renewals(db, date.today(), [record])
        db.commit()
    return serialize(record, date.today(), disabled_holders(db).get(record.id, 0))
