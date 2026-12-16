"""In-app renewal reminders, decisions and subscription history."""

from datetime import date
from hashlib import sha256

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.auth import Principal, current_user, require_operator
from backend.database import get_db
from backend.models import Subscription, SubscriptionEvent, utcnow
from backend.schemas import RenewalDecisionInput
from backend.subscription_records import (
    billing_amount, contract_scope, contracts, disabled_holders, event, event_payload, get_contract,
    renewal_status, require_edit, require_record_edit, serialize,
)

router = APIRouter()


def enqueue_renewals(db: Session, today: date, records: list[Subscription] | None = None) -> int:
    count = 0
    for record in contracts(db) if records is None else records:
        if renewal_status(record, today) not in {"due", "overdue"}:
            continue
        recipient = sha256((record.owner or "").strip().casefold().encode()).hexdigest()[:16]
        key = f"{record.id}:{record.renewal_date}:inbox:{recipient}"
        if db.scalar(select(SubscriptionEvent.id).where(SubscriptionEvent.dedupe_key == key)):
            continue
        amount = billing_amount(record)
        try:
            with db.begin_nested():
                db.add(SubscriptionEvent(subscription_id=record.id, kind="reminder", actor="ZigOS",
                        dedupe_key=key, details={
                            "name": record.name, "owner": record.owner, "renewal_date": record.renewal_date.isoformat(),
                            "cost": float(amount) if amount is not None else None, "currency": record.currency,
                            "billing_cycle": record.billing_cycle, "channel": "in_app",
                            "status": "published" if record.owner else "needs_owner",
                            "action": f"#subscriptions/{record.id}",
                        }))
        except IntegrityError:
            if not db.scalar(select(SubscriptionEvent.id).where(SubscriptionEvent.dedupe_key == key)):
                raise
        else:
            count += 1
    return count


@router.post("/subscriptions/{record_id}/decision", dependencies=[Depends(require_edit)])
def record_decision(record_id: int, payload: RenewalDecisionInput, db: Session = Depends(get_db), user: Principal = Depends(current_user)):
    record = get_contract(db, record_id, user, lock=True)
    require_record_edit(user, record)
    if record.status != "active" or record.renewal_date != payload.renewal_date:
        raise HTTPException(409, "This renewal changed. Refresh the register and try again.")
    if record.renewal_decision != payload.decision:
        db.add(event(record, "decision", {"from": record.renewal_decision, "to": payload.decision,
                     "renewal_date": payload.renewal_date.isoformat()}, user))
        record.renewal_decision = payload.decision
        record.updated_at = utcnow()
    db.commit()
    return serialize(record, date.today(), disabled_holders(db).get(record.id, 0))


@router.get("/subscriptions/{record_id}/history")
def history(record_id: int, db: Session = Depends(get_db), user: Principal = Depends(current_user)):
    get_contract(db, record_id, user)
    rows = db.scalars(select(SubscriptionEvent).where(SubscriptionEvent.subscription_id == record_id)
                     .order_by(SubscriptionEvent.id.desc()))
    return [event_payload(row) for row in rows]


@router.get("/renewals/inbox")
def inbox(db: Session = Depends(get_db), user: Principal = Depends(current_user)):
    rows = db.scalars(select(SubscriptionEvent).join(Subscription).where(SubscriptionEvent.kind == "reminder", contract_scope(user))
                     .order_by(SubscriptionEvent.id.desc()).limit(100))
    return [event_payload(row) for row in rows]


@router.post("/renewals/check", dependencies=[Depends(require_operator), Depends(require_edit)])
def scan_renewals(db: Session = Depends(get_db)):
    count = enqueue_renewals(db, date.today())
    db.commit()
    return {"published": count}
