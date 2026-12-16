"""Tenant owner suggestions and sync bookkeeping from Microsoft Graph."""

from datetime import timedelta, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from backend.auth import Principal, current_user
from backend.database import get_db
from backend.models import DirectoryUser, SyncRun, utcnow

router = APIRouter(tags=["directory"])


def record_run(db: Session, kind: str, error: str | None = None, detail: dict | None = None):
    run = db.get(SyncRun, kind) or SyncRun(kind=kind)
    now = utcnow()
    run.last_attempt_at = now
    run.last_error = error[:500] if error else None
    if error is None:
        run.last_success_at, run.detail = now, detail
    db.add(run)
    db.commit()


def run_payload(db: Session, kind: str) -> dict:
    run = db.get(SyncRun, kind)
    def iso(value):
        return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat() if value else None
    return {"last_attempt_at": iso(run.last_attempt_at) if run else None, "last_success_at": iso(run.last_success_at) if run else None,
            "last_error": run.last_error if run else None, "detail": run.detail if run else None}


def is_due(db: Session, kind: str, every: timedelta) -> bool:
    run = db.get(SyncRun, kind)
    if run is None or run.last_success_at is None:
        return True
    last = run.last_success_at if run.last_success_at.tzinfo else run.last_success_at.replace(tzinfo=utcnow().tzinfo)
    return utcnow() - last >= every


def sync_directory(db: Session, client: httpx.Client) -> int:
    from backend.microsoft365 import _get_all  # shared Graph paging
    users = _get_all(client, "https://graph.microsoft.com/v1.0/users",
                     params={"$select": "id,displayName,userPrincipalName,mail,jobTitle,department,accountEnabled,userType", "$top": "999"})
    members = [user for user in users if user.get("userType", "Member") == "Member"]
    db.execute(delete(DirectoryUser))
    db.add_all(DirectoryUser(id=user["id"], display_name=user.get("displayName"), user_principal_name=user.get("userPrincipalName"),
                             mail=user.get("mail"), job_title=user.get("jobTitle"), department=user.get("department"), account_enabled=user.get("accountEnabled"))
               for user in members)
    db.commit()
    return len(members)


@router.get("/directory/users")
def directory_users(db: Session = Depends(get_db), user: Principal = Depends(current_user)):
    if "contracts" not in user.scopes:
        raise HTTPException(403, "Finance permission is required for the owner directory.")
    rows = db.scalars(select(DirectoryUser).where(DirectoryUser.account_enabled.is_not(False)).order_by(DirectoryUser.display_name))
    return [{"id": row.id, "display_name": row.display_name, "email": row.mail or row.user_principal_name, "job_title": row.job_title}
            for row in rows]
