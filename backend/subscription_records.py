"""Shared subscription records, amounts, flags and API permissions."""

import os
from datetime import date, timedelta, timezone
from decimal import Decimal

from fastapi import Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from backend.auth import Principal, current_user
from backend.models import Subscription, SubscriptionEvent


REVIEW_DAYS = int(os.getenv("ZIG_SUBSCRIPTION_REVIEW_DAYS", "90"))
FINAL_DECISIONS = {"renew", "cancel", "not_applicable"}


def can_edit() -> bool:
    return any(os.getenv(key) == "1" for key in (
        "ZIG_ALLOW_LIVE_SUBSCRIPTION_WRITES", "ZIG_ALLOW_LIVE_API_WRITES",
    ))


def require_edit(_user: Principal = Depends(current_user)):
    if not can_edit():
        raise HTTPException(403, "Subscription editing is disabled in this workspace.")


def contract_scope(user: Principal):
    if "workspace" in user.scopes:
        return Subscription.id.is_not(None)
    if "owned" in user.scopes and user.entra_subject:
        return Subscription.owner_subject == user.entra_subject
    return Subscription.id.is_(None)


def contracts(db: Session, user: Principal | None = None) -> list[Subscription]:
    query = select(Subscription).options(joinedload(Subscription.provider)).where(Subscription.external_account_id.is_(None))
    if user is not None:
        query = query.where(contract_scope(user))
    return list(db.scalars(query.order_by(Subscription.name, Subscription.id)))


def billing_amount(record: Subscription) -> Decimal | None:
    if record.recurring_amount is None or record.pricing_basis == "usage_based":
        return None
    if record.pricing_basis == "per_seat":
        return record.recurring_amount * record.seats if record.seats else None
    return record.recurring_amount


def renewal_status(record: Subscription, today: date) -> str:
    if record.status != "active" or not record.renewal_date:
        return "unscheduled"
    if record.renewal_decision in FINAL_DECISIONS:
        return "decided"
    days = (record.renewal_date - today).days
    if days < 0:
        return "overdue"
    if days <= record.reminder_days:
        return "due"
    return "scheduled"


def iso_timestamp(value):
    if value is None:
        return None
    return value.replace(tzinfo=value.tzinfo or timezone.utc).isoformat()


def snapshot(record: Subscription) -> dict:
    return {
        "provider": record.provider.name, "name": record.name, "owner": record.owner,
        "owner_subject": record.owner_subject, "license_key": record.license_key,
        "department": record.department, "category": record.category, "status": record.status,
        "renewal_date": record.renewal_date.isoformat() if record.renewal_date else None,
        "recurring_amount": float(record.recurring_amount) if record.recurring_amount is not None else None,
        "currency": record.currency, "billing_cycle": record.billing_cycle, "pricing_basis": record.pricing_basis,
        "seats": record.seats, "cost_status": record.cost_status, "reminder_days": record.reminder_days,
        "reviewed_at": record.reviewed_at.isoformat() if record.reviewed_at else None,
        "renewal_decision": record.renewal_decision,
    }


def serialize(record: Subscription, today: date) -> dict:
    amount = billing_amount(record)
    monthly = amount / 12 if amount is not None and record.billing_cycle == "annual" else amount
    annual = amount * 12 if amount is not None and record.billing_cycle == "monthly" else amount
    flags = []
    if record.status != "archived":
        flags = [f"Missing {label}" for label, value in (
            ("owner", record.owner), ("renewal date", record.renewal_date),
            ("cost", True if record.pricing_basis == "usage_based" else amount),
            ("status", record.status), ("category", record.category),
        ) if value is None or value == ""]
        if record.reviewed_at and record.reviewed_at < today - timedelta(days=REVIEW_DAYS):
            flags.append(f"Review older than {REVIEW_DAYS} days")
    return {
        **snapshot(record), "id": record.id, "synthetic": record.synthetic, "flags": flags,
        "billing_amount": float(amount) if amount is not None else None,
        "monthly_amount": float(monthly) if monthly is not None else None,
        "annual_amount": float(annual) if annual is not None else None,
        "updated_at": iso_timestamp(record.updated_at), "renewal_status": renewal_status(record, today),
        "reminder_on": (record.renewal_date - timedelta(days=record.reminder_days)).isoformat()
        if record.renewal_date else None,
    }


def event(record: Subscription, kind: str, details: dict, user: Principal | None = None) -> SubscriptionEvent:
    actor = "Local operator"
    if user:
        actor = f"{user.name[:157 - len(user.id)]} ({user.id})"
    return SubscriptionEvent(subscription_id=record.id, kind=kind,
                             actor=actor, details=details)


def get_contract(db: Session, record_id: int, user: Principal | None = None, *, lock: bool = False) -> Subscription:
    query = select(Subscription).where(Subscription.id == record_id, Subscription.external_account_id.is_(None))
    if user is not None:
        query = query.where(contract_scope(user))
    record = db.scalar(query.with_for_update() if lock else query)
    if record is None:
        raise HTTPException(404, "Subscription was not found.")
    return record


def require_record_edit(user: Principal, record: Subscription):
    if "contracts" not in user.scopes and (
        "owned" not in user.scopes or not user.entra_subject or record.owner_subject != user.entra_subject
    ):
        raise HTTPException(403, "You do not have permission to edit this subscription.")


def event_payload(row: SubscriptionEvent) -> dict:
    return {"id": row.id, "subscription_id": row.subscription_id, "kind": row.kind, "actor": row.actor,
            "created_at": iso_timestamp(row.created_at), "details": row.details}
