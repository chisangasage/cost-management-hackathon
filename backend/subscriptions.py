"""Subscription register and record maintenance routes."""

from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.auth import Principal, current_user
from backend.database import get_db
from backend.models import Provider, Subscription, utcnow
from backend.renewals import enqueue_renewals
from backend.schemas import SubscriptionInput
from backend.subscription_records import contracts, event, get_contract, require_edit, require_record_edit, serialize, snapshot

router = APIRouter()


def apply_input(db: Session, record: Subscription, payload: SubscriptionInput):
    provider = db.scalar(select(Provider).where(func.lower(Provider.name) == payload.provider.lower()).order_by(Provider.id))
    if provider is None:
        provider = Provider(name=payload.provider)
    values = payload.model_dump(exclude={"provider"})
    for field in ("owner_subject", "license_key"):
        if field not in payload.model_fields_set:
            values.pop(field)
    if values.get("owner_subject"):
        values["owner_subject"] = str(values["owner_subject"])
    values["currency"] = payload.currency.upper()
    for field, value in values.items():
        setattr(record, field, value if value != "" else None)
    record.provider = provider
    record.updated_at = utcnow()


@router.get("/subscriptions")
def list_subscriptions(db: Session = Depends(get_db), user: Principal = Depends(current_user)):
    today = date.today()
    return [serialize(record, today) for record in contracts(db, user)]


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
    enqueue_renewals(db, today, [record])
    db.commit()
    return serialize(record, today)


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
    enqueue_renewals(db, today, [record])
    db.commit()
    return serialize(record, today)
