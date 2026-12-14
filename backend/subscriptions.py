"""Subscription register and record maintenance routes."""

from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.database import DATA_MODE, get_db
from backend.models import Provider, Subscription, utcnow
from backend.renewals import enqueue_renewals
from backend.schemas import SubscriptionInput
from backend.subscription_records import contracts, event, get_contract, require_edit, serialize, snapshot

router = APIRouter()


def apply_input(db: Session, record: Subscription, payload: SubscriptionInput):
    provider = db.scalar(select(Provider).where(func.lower(Provider.name) == payload.provider.lower()).order_by(Provider.id))
    if provider is None:
        provider = Provider(name=payload.provider)
    values = payload.model_dump(exclude={"provider"})
    values["currency"] = payload.currency.upper()
    for field, value in values.items():
        setattr(record, field, value if value != "" else None)
    record.provider = provider
    record.updated_at = utcnow()


@router.get("/subscriptions")
def list_subscriptions(db: Session = Depends(get_db)):
    today = date.today()
    return [serialize(record, today) for record in contracts(db)]


@router.post("/subscriptions", status_code=201, dependencies=[Depends(require_edit)])
def create_subscription(payload: SubscriptionInput, db: Session = Depends(get_db)):
    missing = [label for label in ("owner", "category", "status", "recurring_amount") if getattr(payload, label) in (None, "")]
    if missing:
        raise HTTPException(422, f"Complete these fields: {', '.join(missing).replace('recurring_amount', 'cost')}.")
    today = date.today()
    record = Subscription(synthetic=DATA_MODE == "demo", reviewed_at=today)
    apply_input(db, record, payload)
    db.add(record)
    db.flush()
    db.add(event(record, "created", snapshot(record)))
    enqueue_renewals(db, today, [record])
    db.commit()
    return serialize(record, today)


@router.put("/subscriptions/{record_id}", dependencies=[Depends(require_edit)])
def update_subscription(record_id: int, payload: SubscriptionInput, db: Session = Depends(get_db)):
    today = date.today()
    record = get_contract(db, record_id)
    before = snapshot(record)
    if record.renewal_date != payload.renewal_date:
        record.renewal_decision = None
    apply_input(db, record, payload)
    record.reviewed_at = today
    after = snapshot(record)
    changes = {field: {"from": old, "to": after[field]} for field, old in before.items() if old != after[field]}
    db.add(event(record, "updated" if changes else "reviewed", changes))
    enqueue_renewals(db, today, [record])
    db.commit()
    return serialize(record, today)
