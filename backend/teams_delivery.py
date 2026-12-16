"""Send approved renewal reminders through a tenant-authenticated workflow."""

import os
from datetime import date, timedelta
from hashlib import sha256

import httpx
from sqlalchemy import select

from backend.connectors.azure_identity import AzureIdentityError, service_token
from backend.database import SessionLocal
from backend.integration_settings import configuration, validate_workflow_url
from backend.models import RenewalDelivery, Subscription, utcnow
from backend.operational import exclusive_job
from backend.subscription_records import contracts, renewal_status


def verified(db=None) -> bool:
    _, settings = configuration("teams", db)
    return _enabled(settings)


def _enabled(settings: dict) -> bool:
    if settings.get("encrypted"):
        return bool(settings.get("enabled") and settings.get("verified_at"))
    return os.getenv("ZIG_TEAMS_RENEWAL_ENABLED") == "1" and os.getenv("TEAMS_DELIVERY_VERIFIED") == "1"


def queue_renewals(today: date, finance: str):
    with SessionLocal.begin() as db:
        for record in contracts(db):
            status = renewal_status(record, today)
            if status not in {"due", "overdue"}:
                continue
            targets = []
            if record.owner_subject:
                targets.append(("owner", record.owner_subject))
            if finance and (not record.owner_subject or status == "overdue"):
                targets.append(("finance", finance))
            for stage, recipient in targets:
                key = sha256(f"{record.id}:{record.renewal_date}:{stage}:{recipient}".encode()).hexdigest()
                if db.get(RenewalDelivery, key) is None:
                    db.add(RenewalDelivery(id=key, subscription_id=record.id, recipient=recipient, stage=stage,
                                           status="queued", attempts=[{"status": "queued", "at": utcnow().isoformat(),
                                                                       "renewal_date": record.renewal_date.isoformat()}]))


def _record(row: RenewalDelivery, status: str, **extra):
    now = utcnow()
    row.status, row.updated_at = status, now
    row.attempts = [*row.attempts, {"status": status, "at": now.isoformat(), **extra}]


def _notification(row: RenewalDelivery, record: Subscription, recipient: str) -> dict:
    return {"delivery_id": row.id, "recipient": recipient, "stage": row.stage, "subscription": record.name,
            "renewal_date": record.renewal_date.isoformat(),
            "url": os.getenv("ZIG_PUBLIC_ORIGIN", "").rstrip("/") + f"/#subscriptions/{record.id}"}


def _send(client, endpoint, payload):
    try:
        token = service_token("https://service.flow.microsoft.com/")
    except AzureIdentityError:
        return "failed", {"reason": "Workflow authentication failed."}
    try:
        response = client.post(endpoint, json=payload, headers={"Authorization": f"Bearer {token}"})
    except (httpx.ConnectError, httpx.ConnectTimeout):
        return "failed", {"reason": "Could not connect to workflow."}
    except httpx.HTTPError:
        return "unknown", {"reason": "The workflow outcome could not be confirmed."}
    status = response.status_code
    if status in {200, 201}:
        try:
            receipt = response.json()
            if (receipt.get("delivery_id") == payload["delivery_id"] and receipt.get("message_id")
                and isinstance(receipt["message_id"], str)):
                return "delivered", {"message_id": receipt["message_id"][:240], "http_status": status}
        except (AttributeError, ValueError):
            pass
    if 200 <= status < 300:
        return "accepted", {"http_status": status}
    if status == 408 or status >= 500:
        return "unknown", {"http_status": status}
    return "failed", {"http_status": status}


def deliver_renewals(today: date, *, destination_override: str | None = None, workflow_override: str | None = None):
    settings, record = configuration("teams")
    if not destination_override and not _enabled(record):
        return {"status": "disabled"}
    endpoint = workflow_override if destination_override and workflow_override else settings["workflow_url"]
    validate_workflow_url(endpoint)
    results = {}
    with exclusive_job("teams-renewal-delivery") as acquired:
        if not acquired:
            return {"status": "already_running"}
        if destination_override:
            with httpx.Client(timeout=35) as client:
                key = sha256(f"teams-staging-test:{today}:{destination_override}".encode()).hexdigest()
                status, detail = _send(client, endpoint, {"delivery_id": key, "recipient": destination_override, "stage": "test",
                                                         "subscription": "Cost Management staging test", "renewal_date": today.isoformat(),
                                                         "url": os.getenv("ZIG_PUBLIC_ORIGIN", "")})
                return {"status": status, **detail}
        queue_renewals(today, settings["finance_recipient"])
        with SessionLocal.begin() as db:
            stale = db.scalars(select(RenewalDelivery).where(RenewalDelivery.status == "sending",
                                                            RenewalDelivery.updated_at < utcnow() - timedelta(minutes=5)))
            for row in stale:
                _record(row, "unknown", reason="The previous attempt was interrupted. Verify the workflow run before retrying.")
            rows = db.scalars(select(RenewalDelivery.id).where(RenewalDelivery.status.in_(("queued", "retry")))
                              .order_by(RenewalDelivery.updated_at, RenewalDelivery.id).limit(100)).all()
        with httpx.Client(timeout=35) as client:
            for row_id in rows:
                with SessionLocal.begin() as db:
                    row = db.get(RenewalDelivery, row_id, with_for_update=True)
                    record = db.get(Subscription, row.subscription_id)
                    scheduled = row.attempts[0]["renewal_date"]
                    valid_owner = row.stage != "owner" or record.owner_subject == row.recipient
                    if (not valid_owner or str(record.renewal_date) != scheduled
                        or renewal_status(record, today) not in {"due", "overdue"}):
                        _record(row, "cancelled")
                        continue
                    payload = _notification(row, record, row.recipient)
                    _record(row, "sending")
                status, detail = _send(client, endpoint, payload)
                with SessionLocal.begin() as db:
                    row = db.get(RenewalDelivery, row_id, with_for_update=True)
                    _record(row, status, **detail)
                results[status] = results.get(status, 0) + 1
    return results
