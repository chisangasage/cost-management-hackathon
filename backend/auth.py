"""ZigOS handoff, browser sessions, and server-side permissions."""

import json
import os
import re
import secrets
import time
from dataclasses import dataclass
from hashlib import sha256
from urllib.parse import urlencode, urlsplit
from uuid import UUID

import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete
from sqlalchemy.orm import Session

from backend.database import DATA_MODE, get_db
from backend.models import SessionTicket

router = APIRouter(prefix="/api/auth")
SESSION_COOKIE = "__Host-zig_cost_session"
LOGIN_COOKIE = "__Host-zig_cost_login"
LOGIN_SECONDS = 600
SESSION_SECONDS = 8 * 60 * 60
ALL_SCOPES = frozenset({"workspace", "contracts", "owned", "departments", "integrations"})
PERMISSIONS = {
    ("read", "workspace"): "workspace",
    ("manage", "subscriptions"): "contracts",
    ("manage", "owned_records"): "owned",
    ("read", "department_costs"): "departments",
    ("manage", "integrations"): "integrations",
}


@dataclass(frozen=True)
class Principal:
    id: str
    name: str
    email: str | None
    entra_subject: str | None
    scopes: frozenset[str]
    departments: tuple[str, ...] = ()

    def public(self) -> dict:
        return {"id": self.id, "name": self.name, "email": self.email, "entra_subject": self.entra_subject,
                "scopes": sorted(self.scopes), "departments": self.departments}


LOCAL_OPERATOR = Principal("local-operator", "Local operator", None, None, ALL_SCOPES)
LOOPBACK_ADDRESSES = {"127.0.0.1", "::1"}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


@dataclass(frozen=True)
class AuthSettings:
    api: str
    frontend: str
    slug: str
    origin: str
    cipher: Fernet
    timeout: float


def settings() -> AuthSettings:
    api = os.getenv("ZIGOS_API_BASE_URL", "").rstrip("/")
    frontend = os.getenv("ZIGOS_FRONTEND_BASE_URL", "").rstrip("/")
    slug = os.getenv("ZIGOS_APP_SLUG", "cost-mgmt-monitoring")
    origin = os.getenv("ZIG_PUBLIC_ORIGIN", "").rstrip("/")
    try:
        targets = [urlsplit(value) for value in (api, frontend, origin)]
        if any(url.scheme != "https" or not url.hostname or url.username or url.query or url.fragment for url in targets):
            raise ValueError
        if targets[1].path or targets[2].path or not re.fullmatch(r"[a-z0-9-]{1,100}", slug):
            raise ValueError
        if not targets[0].path:
            api += "/api/v1"
        cipher = Fernet(os.environ["ZIG_SESSION_KEY"].encode())
        timeout = float(os.getenv("ZIGOS_REQUEST_TIMEOUT_SECONDS", "10"))
        if not 0 < timeout <= 30:
            raise ValueError
    except (KeyError, ValueError):
        raise HTTPException(503, "ZigOS sign-in needs this workspace’s HTTPS URL and session configuration. Contact your workspace administrator.") from None
    return AuthSettings(api, frontend, slug, origin, cipher, timeout)


def same_origin(request: Request, origin: str) -> None:
    if request.headers.get("origin") != origin:
        raise HTTPException(403, "The request must come from this workspace.")


def local_access(request: Request) -> bool:
    if os.getenv("ZIG_LOCAL_ACCESS") != "1" or os.getenv("ZIG_HOSTED") == "1":
        return False
    server = request.scope.get("server")
    headers = request.headers
    host = headers.get("host")
    if (server is None or server[0] not in LOOPBACK_ADDRESSES or request.client is None
            or request.client.host not in LOOPBACK_ADDRESSES or request.scope["scheme"] != "http"):
        raise HTTPException(403, "Local access requires a direct connection from this computer.")
    if any(name in {"forwarded", "via", "x-real-ip"} or name.startswith("x-forwarded-") for name in headers):
        raise HTTPException(403, "Local access requires a direct connection from this computer.")
    port = server[1]
    suffix = "" if port == 80 else f":{port}"
    # Pin the Host and check browser origin metadata even for read requests.
    if host not in {f"localhost{suffix}", f"127.0.0.1{suffix}", f"[::1]{suffix}"}:
        raise HTTPException(403, "Open Cost Management at its localhost address.")
    if headers.get("sec-fetch-site") not in (None, "same-origin", "none"):
        raise HTTPException(403, "The request must come from this workspace.")
    if "origin" in headers or request.method not in SAFE_METHODS:
        same_origin(request, f"http://{host}")
    return True


def digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def _cookie(response: Response, name: str, value: str, age: int):
    response.set_cookie(name, value, max_age=age, path="/", httponly=True, secure=True, samesite="lax")


def _clear_cookie(response: Response, name: str):
    response.delete_cookie(name, path="/", secure=True, httponly=True, samesite="lax")


def _upstream(config: AuthSettings, method: str, path: str, **kwargs) -> dict:
    try:
        response = httpx.request(method, config.api + path, timeout=config.timeout, **kwargs)
        if response.status_code in (400, 401, 403, 422):
            raise HTTPException(401, "This ZigOS sign-in is invalid or expired.")
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError
        return payload
    except (httpx.HTTPError, ValueError):
        raise HTTPException(503, "ZigOS is temporarily unavailable.") from None


def _assignments(key: str, principal_id: str):
    try:
        data = json.loads(os.getenv(key, "{}"))
        return data.get(principal_id) if isinstance(data, dict) else None
    except ValueError:
        return None


def _profile(profile: dict, app_slug: str) -> Principal:
    user_id = profile.get("id") or profile.get("sub")
    if not isinstance(user_id, str) or not user_id or len(user_id) > 100 or profile.get("is_active") is False:
        raise HTTPException(403, "Your ZigOS account has no access to this workspace.")
    scopes = set()
    for entry in profile.get("app_roles") or []:
        if not isinstance(entry, dict):
            continue
        role = entry.get("role") or {}
        if not isinstance(role, dict):
            continue
        slug = role.get("app_slug") or entry.get("app_slug")
        if slug and slug != app_slug:
            continue
        if slug == app_slug and role.get("is_app_admin") is True:
            scopes.update(ALL_SCOPES)
        for item in role.get("permissions") or []:
            if isinstance(item, dict) and item.get("app_slug") == app_slug:
                scope = PERMISSIONS.get((str(item.get("action")), str(item.get("resource"))))
                if scope:
                    scopes.add(scope)
    if "contracts" in scopes or "integrations" in scopes:
        scopes.add("workspace")
    if not scopes:
        raise HTTPException(403, "Request access to Cost Management in ZigOS.")
    raw_subject = profile.get("entra_object_id") or profile.get("microsoft_oid") or profile.get("oid")
    raw_subject = raw_subject or _assignments("ZIGOS_ENTRA_SUBJECTS", user_id)
    try:
        subject = str(UUID(str(raw_subject))) if raw_subject else None
    except ValueError:
        subject = None
    departments = _assignments("ZIGOS_DEPARTMENT_ASSIGNMENTS", user_id)
    email = profile.get("email")
    name = profile.get("name") or profile.get("full_name") or email or user_id
    return Principal(user_id, str(name), email if isinstance(email, str) else None, subject, frozenset(scopes),
                     tuple(value for value in departments if isinstance(value, str)) if isinstance(departments, list) else ())


def fetch_profile(config: AuthSettings, token: str) -> Principal:
    return _profile(_upstream(config, "GET", "/users/me", headers={"Authorization": f"Bearer {token}"}), config.slug)


def current_user(request: Request, db: Session = Depends(get_db)) -> Principal:
    if local_access(request):
        return LOCAL_OPERATOR
    config = settings()
    if request.method not in SAFE_METHODS:
        same_origin(request, config.origin)
    value = request.cookies.get(SESSION_COOKIE)
    ticket = db.get(SessionTicket, digest(value)) if value else None
    if ticket is None or ticket.kind != "session" or ticket.expires_at <= time.time():
        raise HTTPException(401, "Sign in to ZigOS to continue.")
    try:
        token = config.cipher.decrypt(ticket.secret.encode()).decode()
    except (InvalidToken, UnicodeError):
        raise HTTPException(401, "Sign in to ZigOS again.") from None
    return fetch_profile(config, token)


def require_workspace(user: Principal = Depends(current_user)) -> Principal:
    if "workspace" not in user.scopes:
        raise HTTPException(403, "Workspace-wide access is required.")
    return user


def require_integrations(user: Principal = Depends(current_user)) -> Principal:
    if "integrations" not in user.scopes:
        raise HTTPException(403, "Integration management permission is required.")
    return user


def require_operator(user: Principal = Depends(current_user)) -> Principal:
    if user.scopes.isdisjoint({"contracts", "integrations"}):
        raise HTTPException(403, "Finance or Integration management permission is required.")
    return user


@router.get("/mode")
def authentication_mode(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return {"data_mode": DATA_MODE, "sign_in_required": not local_access(request)}


@router.get("/login")
def login(request: Request, db: Session = Depends(get_db)):
    if local_access(request):
        return RedirectResponse("/", status_code=303)
    config = settings()
    state, cookie = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    now = int(time.time())
    db.execute(delete(SessionTicket).where(SessionTicket.expires_at <= now))
    db.add(SessionTicket(digest=digest(cookie), kind="login", secret=digest(state), expires_at=now + LOGIN_SECONDS))
    db.commit()
    return_url = config.origin + "/auth/callback?" + urlencode({"state": state})
    url = config.frontend + "/login?" + urlencode({"app": config.slug, "return_url": return_url})
    response = RedirectResponse(url, status_code=303, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    _cookie(response, LOGIN_COOKIE, cookie, LOGIN_SECONDS)
    return response


class ExchangeInput(BaseModel):
    code: str = Field(min_length=1, max_length=512)
    state: str = Field(min_length=1, max_length=128)
    app: str = Field(min_length=1, max_length=100)


@router.post("/zigos/exchange-code")
def exchange(payload: ExchangeInput, request: Request, response: Response, db: Session = Depends(get_db)):
    config = settings()
    same_origin(request, config.origin)
    cookie = request.cookies.get(LOGIN_COOKIE)
    if not cookie or payload.app != config.slug:
        raise HTTPException(401, "Start a new sign-in from the workspace.")
    consumed = db.execute(delete(SessionTicket).where(
        SessionTicket.digest == digest(cookie), SessionTicket.kind == "login",
        SessionTicket.secret == digest(payload.state), SessionTicket.expires_at > int(time.time()),
    )).rowcount
    db.commit()
    if consumed != 1:
        raise HTTPException(401, "Start a new sign-in from the workspace.")
    result = _upstream(config, "POST", "/auth/sso/exchange-code", json={"code": payload.code, "app_slug": config.slug})
    token = result.get("access_token")
    if not isinstance(token, str) or not token:
        raise HTTPException(503, "ZigOS did not issue a session.")
    user = fetch_profile(config, token)
    session = secrets.token_urlsafe(32)
    previous = request.cookies.get(SESSION_COOKIE)
    if previous:
        db.execute(delete(SessionTicket).where(SessionTicket.digest == digest(previous), SessionTicket.kind == "session"))
    db.add(SessionTicket(digest=digest(session), kind="session", secret=config.cipher.encrypt(token.encode()).decode(),
                         expires_at=int(time.time()) + SESSION_SECONDS))
    db.commit()
    _clear_cookie(response, LOGIN_COOKIE)
    _cookie(response, SESSION_COOKIE, session, SESSION_SECONDS)
    response.headers["Cache-Control"] = "no-store"
    return user.public()


@router.get("/me")
def me(response: Response, user: Principal = Depends(current_user)):
    response.headers["Cache-Control"] = "no-store"
    return user.public()


@router.post("/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    same_origin(request, settings().origin)
    value = request.cookies.get(SESSION_COOKIE)
    if value:
        db.execute(delete(SessionTicket).where(SessionTicket.digest == digest(value), SessionTicket.kind == "session"))
        db.commit()
    _clear_cookie(response, SESSION_COOKIE)
    _clear_cookie(response, LOGIN_COOKIE)
    response.headers["Cache-Control"] = "no-store"
    return {"url": "/api/auth/login"}
