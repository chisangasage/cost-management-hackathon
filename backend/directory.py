"""Tenant people from Microsoft Graph: the owner picker, the signed-in profile, and sync bookkeeping.

The app has no sign-in yet, so the profile shown in the sidebar is the user named by
ZIG_PROFILE_UPN in the env file. Owners are picked from the tenant directory, cached locally
and refreshed with the daily sync.
"""

import base64
import os
import time
from datetime import timedelta, timezone

import httpx
from fastapi import Request, APIRouter, Depends, HTTPException, Response
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from backend.auth import current_user
from backend.database import get_db
from backend.models import DirectoryUser, SyncRun, utcnow

router = APIRouter(tags=["directory"])
_photo_cache: dict[str, tuple[float, bytes | None, str]] = {}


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
def directory_users(db: Session = Depends(get_db)):
    rows = db.scalars(select(DirectoryUser).where(DirectoryUser.account_enabled.is_not(False)).order_by(DirectoryUser.display_name))
    return [{"id": row.id, "display_name": row.display_name, "email": row.mail or row.user_principal_name, "job_title": row.job_title}
            for row in rows]


def _profile_user(db: Session, email: str | None = None) -> DirectoryUser | None:
    upn = (email or os.getenv("ZIG_PROFILE_UPN") or "").strip().lower()
    if not upn:
        return None
    return next((row for row in db.scalars(select(DirectoryUser))
                 if upn in ((row.user_principal_name or "").lower(), (row.mail or "").lower())), None)


def _photo_data_url(user: DirectoryUser | None) -> str | None:
    """Graph photo as a data: URL (an <img> request can't carry the sign-in token)."""
    from backend.microsoft365 import _graph_token, graph_configured
    if user is None or not graph_configured():
        return None
    cached = _photo_cache.get(user.id)
    if cached is None or cached[0] < time.time():
        try:
            response = httpx.get(f"https://graph.microsoft.com/v1.0/users/{user.id}/photos/96x96/$value", timeout=20,
                                 headers={"Authorization": f"Bearer {_graph_token()}"})
            body = response.content if response.status_code == 200 else None
        except Exception:
            body = None
        cached = (time.time() + 6 * 3600, body, response.headers.get("content-type", "image/jpeg") if body else "")
        _photo_cache[user.id] = cached
    return f"data:{cached[2]};base64,{base64.b64encode(cached[1]).decode()}" if cached[1] else None


@router.get("/me")
def me(request: Request, db: Session = Depends(get_db)):
    signed_in = current_user(request)
    person = _profile_user(db, signed_in.email)
    return {
        "display_name": (person.display_name if person else None) or signed_in.name,
        "email": signed_in.email,
        "job_title": signed_in.job_title or (person.job_title if person else None),
        "department": person.department if person else None,
        "role": signed_in.role,
        "photo": signed_in.photo or _photo_data_url(person),
    }


@router.get("/me/photo")
def my_photo(db: Session = Depends(get_db)):
    from backend.microsoft365 import GraphError, _graph_token, graph_configured
    user = _profile_user(db)
    if user is None or not graph_configured():
        raise HTTPException(404, "No profile photo.")
    cached = _photo_cache.get(user.id)
    if cached is None or cached[0] < time.time():
        try:
            response = httpx.get(f"https://graph.microsoft.com/v1.0/users/{user.id}/photos/96x96/$value", timeout=20,
                                 headers={"Authorization": f"Bearer {_graph_token()}"})
            body = response.content if response.status_code == 200 else None
            cached = (time.time() + 6 * 3600, body, response.headers.get("content-type", "image/jpeg"))
        except (GraphError, httpx.HTTPError):
            cached = (time.time() + 300, None, "")
        _photo_cache[user.id] = cached
    if cached[1] is None:
        raise HTTPException(404, "No profile photo.")
    return Response(cached[1], media_type=cached[2], headers={"Cache-Control": "private, max-age=21600"})
