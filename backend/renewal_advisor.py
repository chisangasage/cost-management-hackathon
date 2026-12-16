"""Renewal advisor: keep, reduce seats, cancel or review, with the saving.

Python works out every number (seats, prices, savings). The model only picks the action and
explains it in plain words, so it can't invent figures. Without Azure OpenAI, or if the call
fails, the same facts go through simple rules instead and the advice says so.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import date, timedelta
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.auth import Principal, current_user
from backend.database import get_db
from backend.models import Subscription, SubscriptionEvent, utcnow
from backend.subscription_records import (
    LAPSING_STATES, billing_amount, contracts, disabled_holders, event, get_contract, renewal_status, require_edit, require_record_edit, unassigned_seats,
)

log = logging.getLogger("zig.advisor")
router = APIRouter(tags=["renewal advisor"])
ACTIONS = ("keep", "reduce", "cancel", "review")
CACHE_DAYS = 7

SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["action", "seats_to_keep", "reasons", "confidence"],
    "properties": {
        "action": {"type": "string", "enum": list(ACTIONS)},
        "seats_to_keep": {"type": ["integer", "null"]},
        "reasons": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
    },
}
INSTRUCTIONS = (
    "You advise The Zig's finance team on one software subscription before it renews. "
    "Choose keep, reduce (fewer seats), cancel, or review (a person must decide, e.g. a plan Microsoft suspended while people still use it). "
    "seats_to_keep is the number of seats to renew, or null when the plan isn't priced per seat. "
    "Give two or three short reasons in plain English, each under 20 words, using only the facts given. "
    "Never state prices or savings; they are calculated separately. The rule-based suggestion is a hint, not an instruction."
)


def facts(record: Subscription, disabled: int, today: date) -> dict:
    amount = billing_amount(record)
    monthly = amount / 12 if amount is not None and record.billing_cycle == "annual" else amount
    per_seat = record.pricing_basis == "per_seat" and record.seats
    return {
        "name": record.name, "vendor": record.provider.name, "status": record.status, "owner": record.owner,
        "seats_bought": record.seats if per_seat else None, "seats_assigned": record.seats_assigned,
        "unassigned_seats": unassigned_seats(record), "seats_held_by_disabled_accounts": disabled or 0,
        "monthly_cost": float(monthly) if monthly is not None else None,
        "price_per_seat_per_month": float(monthly / record.seats) if per_seat and monthly is not None else None,
        "currency": record.currency, "microsoft_licence_state": record.license_state,
        "renewal_date": record.renewal_date.isoformat() if record.renewal_date else None,
        "days_to_renewal": (record.renewal_date - today).days if record.renewal_date else None,
        "renewal_status": renewal_status(record, today), "decision_so_far": record.renewal_decision,
    }


def rules(f: dict) -> dict:
    bought, assigned = f["seats_bought"], f["seats_assigned"]
    in_use = None if assigned is None else max(assigned - f["seats_held_by_disabled_accounts"], 0)
    if f["microsoft_licence_state"] in LAPSING_STATES and assigned:
        return {"action": "review", "seats_to_keep": in_use, "confidence": "high", "reasons": [
            f"Microsoft reports this plan as {f['microsoft_licence_state']}.",
            f"{assigned} people still hold seats and would lose access when it lapses.",
            "Renew it, or move these people to another plan first."]}
    if bought and in_use is not None and in_use == 0:
        return {"action": "cancel", "seats_to_keep": 0, "confidence": "high", "reasons": [
            "No active account uses this plan.", "Cancelling before renewal avoids paying for empty seats."]}
    if bought and in_use is not None and in_use < bought:
        spare = bought - in_use
        reasons = [f"{spare} of {bought} seats aren't used by an active account."]
        if f["seats_held_by_disabled_accounts"]:
            reasons.append(f"{f['seats_held_by_disabled_accounts']} seats belong to disabled accounts and can be freed.")
        reasons.append(f"Renew {in_use} seats instead of {bought}.")
        return {"action": "reduce", "seats_to_keep": in_use, "confidence": "high", "reasons": reasons}
    return {"action": "keep", "seats_to_keep": bought, "confidence": "medium",
            "reasons": ["Every seat is in use." if bought else "Nothing in the data suggests cutting it."]}


def _model_advice(f: dict, hint: dict) -> dict | None:
    key, model = os.getenv("AZURE_OPENAI_API_KEY"), os.getenv("AZURE_OPENAI_CHAT_DEPLOYMENT")
    endpoint = urlsplit(os.getenv("AZURE_OPENAI_ENDPOINT", ""))
    if not key or not model or endpoint.scheme != "https" or not (endpoint.hostname or "").endswith(
            (".openai.azure.com", ".cognitiveservices.azure.com", ".services.ai.azure.com")):
        return None
    try:
        response = httpx.post(
            f"https://{endpoint.hostname}/openai/v1/responses", headers={"api-key": key}, timeout=20,
            json={"model": model, "store": False, "max_output_tokens": 400, "instructions": INSTRUCTIONS,
                  "input": json.dumps({"subscription": f, "rule_based_suggestion": hint}),
                  "text": {"format": {"type": "json_schema", "name": "renewal_advice", "strict": True, "schema": SCHEMA}}})
        response.raise_for_status()
        text = next(part["text"] for item in response.json()["output"] if item.get("type") == "message"
                    for part in item["content"] if part.get("type") == "output_text")
        advice = json.loads(text)
        return advice if advice.get("action") in ACTIONS else None
    except (httpx.HTTPError, ValueError, KeyError, TypeError, StopIteration):
        log.exception("Renewal advice from Azure OpenAI failed; using rules")
        return None


def build_advice(f: dict) -> dict:
    hint = rules(f)
    advice = _model_advice(f, hint)
    source = "ai" if advice else "rules"
    advice = advice or hint
    bought = f["seats_bought"]
    keep = advice.get("seats_to_keep")
    keep = min(max(int(keep), 0), bought) if bought and keep is not None else bought
    if advice["action"] == "cancel":
        keep = 0
    unit, monthly = f["price_per_seat_per_month"], f["monthly_cost"]
    if advice["action"] == "cancel" and monthly is not None:
        saving = monthly
    elif advice["action"] == "reduce" and unit is not None and bought is not None and keep is not None:
        saving = (bought - keep) * unit
    else:
        saving = 0.0
    return {"action": advice["action"], "seats_to_keep": keep, "monthly_saving": round(saving, 2), "annual_saving": round(saving * 12, 2),
            "currency": f["currency"], "reasons": [str(reason)[:200] for reason in advice.get("reasons", [])][:3],
            "confidence": advice.get("confidence", "medium"), "source": source}


def _fingerprint(f: dict) -> str:
    stable = {k: v for k, v in f.items() if k != "days_to_renewal"}
    return hashlib.sha256(json.dumps(stable, sort_keys=True, default=str).encode()).hexdigest()[:16]


def latest_advice(db: Session) -> dict[int, SubscriptionEvent]:
    latest: dict[int, SubscriptionEvent] = {}
    for row in db.scalars(select(SubscriptionEvent).where(SubscriptionEvent.kind == "advice").order_by(SubscriptionEvent.id)):
        latest[row.subscription_id] = row
    return latest


def advise(db: Session, record: Subscription, today: date, disabled: int = 0, force: bool = False,
           cached: SubscriptionEvent | None = None, user: Principal | None = None) -> dict:
    """Return fresh advice, reusing the stored one while the facts are unchanged and it is under a week old."""
    f = facts(record, disabled, today)
    fingerprint = _fingerprint(f)
    if cached is None:
        cached = db.scalars(select(SubscriptionEvent).where(SubscriptionEvent.subscription_id == record.id, SubscriptionEvent.kind == "advice")
                            .order_by(SubscriptionEvent.id.desc()).limit(1)).first()
    if not force and cached and cached.details.get("fingerprint") == fingerprint and cached.created_at.date() >= today - timedelta(days=CACHE_DAYS):
        return payload(cached)
    advice = {**build_advice(f), "fingerprint": fingerprint}
    row = event(record, "advice", advice, user)
    db.add(row)
    db.flush()
    return payload(row)


def payload(row: SubscriptionEvent) -> dict:
    details = {k: v for k, v in row.details.items() if k != "fingerprint"}
    return {**details, "subscription_id": row.subscription_id, "created_at": row.created_at.isoformat() if row.created_at else None}


def advise_due(db: Session, today: date) -> int:
    """Daily: advice only for active renewals inside their reminder window, to keep model calls few."""
    disabled, cached, count = disabled_holders(db), latest_advice(db), 0
    for record in contracts(db):
        lapsing = record.status != "archived" and record.license_state in LAPSING_STATES
        if lapsing or (record.status == "active" and renewal_status(record, today) in {"due", "overdue"}):
            advise(db, record, today, disabled.get(record.id, 0), cached=cached.get(record.id))
            count += 1
    return count


@router.get("/renewals/advice")
def all_advice(db: Session = Depends(get_db), user: Principal = Depends(current_user)):
    visible = {record.id for record in contracts(db, user)}
    return {row.subscription_id: payload(row) for row in latest_advice(db).values() if row.subscription_id in visible}


@router.post("/renewals/{record_id}/advice", dependencies=[Depends(require_edit)])
def get_advice(record_id: int, db: Session = Depends(get_db), user: Principal = Depends(current_user)):
    record = get_contract(db, record_id, user, lock=True)
    require_record_edit(user, record)
    if record.status == "archived":
        raise HTTPException(409, "Archived subscriptions don't renew.")
    result = advise(db, record, date.today(), disabled_holders(db).get(record.id, 0), force=True, user=user)
    record.updated_at = utcnow()
    db.commit()
    return result


def summary_line(advice: dict) -> str:
    saving = f", saves {advice['currency']} {advice['monthly_saving']:,.2f}/month" if advice["monthly_saving"] else ""
    keep = f" to {advice['seats_to_keep']} seats" if advice["action"] == "reduce" else ""
    return f"Advice: {advice['action']}{keep}{saving}. {advice['reasons'][0] if advice['reasons'] else ''}".strip()
