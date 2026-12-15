"""ZigOS sign-in and role permissions (same flow as the Access Requests Manager).

The browser is sent to the ZigOS login page, ZigOS redirects back to /auth/callback?code=...,
and the frontend swaps that one-time code for tokens through POST /auth/zigos/exchange-code.
Every API call then carries the ZigOS access token; the middleware checks it against
ZigOS GET /users/me (cached briefly) and maps the profile to viewer, finance or admin.
"""
from __future__ import annotations

import logging
import os
import re
import time
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from backend.database import DATA_MODE

log = logging.getLogger("zig.auth")
router = APIRouter(prefix="/auth", tags=["auth"])

# Who is making the current request, for the history log (None for scheduled jobs).
actor: ContextVar[str | None] = ContextVar("zig_actor", default=None)
RANKS = {"viewer": 1, "finance": 2, "admin": 3}
PROFILE_TTL = 30
_profiles: dict[str, tuple[float, "User | None"]] = {}

# Writes that only admins may run, and writes any signed-in user may run (calculators, not data changes).
ADMIN_WRITES = (r"^/m365/sync$", r"^/renewals/notify$", r"^/renewals/check$", r"^/imports$", r"^/budgets$", r"^/intelligence/tenant-scans")
VIEWER_WRITES = (r"^/intelligence/deployment-(meter-)?estimates$", r"^/assistant/chat$")
# Writes where the route itself decides (finance, or the subscription's owner).
ROW_WRITES = (r"^/subscriptions/\d+$", r"^/subscriptions/\d+/decision$", r"^/renewals/\d+/advice$")
PUBLIC = (r"^/health$", r"^/ready$", r"^/auth/")


@dataclass
class User:
    email: str
    name: str
    role: str
    job_title: str | None = None
    photo: str | None = None

    def at_least(self, role: str) -> bool:
        return RANKS[self.role] >= RANKS[role]

    def owns(self, owner: str | None) -> bool:
        return bool(owner) and owner.strip().lower() in {self.email.lower(), self.name.lower()}


def slug() -> str:
    return os.getenv("ZIGOS_APP_SLUG", "cost-management").lower()


def zigos_api() -> str:
    return os.getenv("ZIGOS_API_BASE", "").rstrip("/")


def mode() -> str:
    """zigos: real sign-in. local: one configured user, for demo data or local testing only."""
    if zigos_api():
        return "zigos"
    if DATA_MODE == "demo" or os.getenv("ZIG_AUTH_LOCAL") == "1":
        return "local"
    return "off"


def local_user() -> User:
    email = os.getenv("ZIG_PROFILE_UPN") or "local@thezig.io"
    role = os.getenv("ZIG_LOCAL_ROLE", "admin")
    return User(email=email, name=email.split("@")[0], role=role if role in RANKS else "viewer")


def _matches(app_slug: str | None) -> bool:
    return not app_slug or app_slug.lower() == slug()


def role_for(profile: dict) -> str | None:
    """Fail closed: no matching role or permission for this app means no access."""
    if not profile.get("is_active", True):
        return None
    if profile.get("is_super_admin"):
        return "admin"
    roles = [entry.get("role") or {} for entry in profile.get("app_roles") or [] if _matches(entry.get("app_slug"))]
    if any(role.get("is_app_admin") for role in roles):
        return "admin"
    primary = profile.get("role") or {}
    if primary.get("is_system_role") and slug() in [app.lower() for app in profile.get("accessible_apps") or []]:
        return "admin"
    permissions = [p for role in [primary, *roles] for p in role.get("permissions") or [] if _matches(p.get("app_slug"))]
    pairs = {(p.get("action", "").lower(), p.get("resource", "").lower()) for p in permissions}
    names = {(role.get("name") or "").lower() for role in roles}
    if ("manage", "costs") in pairs or any("admin" in name for name in names):
        return "admin"
    if pairs & {("manage", "subscriptions"), ("write", "subscriptions")} or any("finance" in name for name in names):
        return "finance"
    if roles or pairs or slug() in [app.lower() for app in profile.get("accessible_apps") or []]:
        return "viewer"
    return None


def _zigos(method: str, path: str, token: str | None = None, json: dict | None = None) -> httpx.Response:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    with httpx.Client(base_url=zigos_api() + "/", timeout=15) as client:
        return client.request(method, path, headers=headers, json=json)


def _user(profile: dict, role: str) -> User:
    name = f"{profile.get('first_name', '')} {profile.get('last_name', '')}".strip() or profile.get("email", "")
    return User(email=profile.get("email", ""), name=name, role=role, job_title=profile.get("job_title"), photo=profile.get("photo_data_url"))


def user_for_token(token: str) -> User | None:
    cached = _profiles.get(token)
    if cached and cached[0] > time.monotonic():
        return cached[1]
    try:
        response = _zigos("GET", "users/me", token)
    except httpx.HTTPError:
        log.exception("ZigOS users/me call failed")
        raise HTTPException(503, "Sign-in service is unavailable. Try again in a minute.")
    user = None
    if response.status_code == 200:
        profile = response.json()
        role = role_for(profile)
        user = _user(profile, role) if role else User(email=profile.get("email", ""), name="", role="viewer", job_title="no-access")
    _profiles[token] = (time.monotonic() + PROFILE_TTL, user)
    return user


def current_user(request: Request) -> User:
    user = request.scope.get("zig_user")
    if user is None:
        raise HTTPException(401, "Sign in to continue.")
    return user


def require_row_edit(user: User, owner: str | None, fields: set[str] | None = None) -> None:
    """Finance and admins can change any subscription; an owner can change their own, but not its price or owner."""
    if user.at_least("finance"):
        return
    if not user.owns(owner):
        raise HTTPException(403, "Only Finance or this subscription's owner can change it.")
    if fields and fields & {"owner", "recurring_amount", "cost_status", "currency"}:
        raise HTTPException(403, "Only Finance can change a subscription's price or owner.")


FRONTEND = Path(__file__).resolve().parents[1] / "frontend" / "dist"


def _is_static(request: Request) -> bool:
    """The built single-page app and its assets are public; every other path is the API."""
    if request.method not in ("GET", "HEAD"):
        return False
    path = request.url.path.lstrip("/")
    return path == "" or path == "index.html" or (".." not in path and (FRONTEND / path).is_file())


def _required(method: str, path: str) -> str | None:
    if method in ("GET", "HEAD", "OPTIONS") or any(re.search(p, path) for p in VIEWER_WRITES + ROW_WRITES):
        return "viewer"
    if any(re.search(p, path) for p in ADMIN_WRITES):
        return "admin"
    return "finance"


async def middleware(request: Request, call_next):
    path = request.url.path
    if request.method == "OPTIONS" or any(re.search(p, path) for p in PUBLIC) or _is_static(request):
        return await call_next(request)
    current = mode()
    if current == "off":
        log.error("Sign-in isn't configured: set ZIGOS_API_BASE")
        return JSONResponse({"detail": "Sign-in isn't configured. Ask an admin to set up ZigOS sign-in."}, 503)
    if current == "local":
        user = local_user()
    else:
        header = request.headers.get("authorization", "")
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        try:
            user = user_for_token(token) if token else None
        except HTTPException as error:
            return JSONResponse({"detail": error.detail}, error.status_code)
        if user is None:
            log.info("401 %s %s: missing or expired token", request.method, path)
            return JSONResponse({"detail": "Your session has ended. Sign in again."}, 401)
        if user.job_title == "no-access":
            log.warning("403 %s %s: %s has no Cost Management role", request.method, path, user.email)
            return JSONResponse({"detail": "You don't have access to Cost Management yet. Ask an admin for access."}, 403)
    needed = _required(request.method, path)
    if not user.at_least(needed):
        log.warning("403 %s %s: %s is %s, needs %s", request.method, path, user.email, user.role, needed)
        return JSONResponse({"detail": f"This needs the {needed.title()} role. Ask an admin if you need it."}, 403)
    request.scope["zig_user"] = user
    actor.set(user.name or user.email)
    return await call_next(request)


class CodeInput(BaseModel):
    code: str


class RefreshInput(BaseModel):
    refresh_token: str


@router.get("/config")
def config(request: Request):
    """Where to send someone who isn't signed in."""
    current = mode()
    if current != "zigos":
        return {"mode": current, "login_url": None}
    return_url = os.getenv("ZIGOS_RETURN_URL") or f"{request.base_url}auth/callback"
    base = os.getenv("ZIGOS_BASE_URL", "").rstrip("/")
    login = f"{base}/login?{urlencode({'app': slug(), 'return_url': return_url})}" if base else None
    return {"mode": current, "login_url": login}


def _tokens(response: httpx.Response, message: str) -> dict:
    if response.status_code != 200:
        log.warning("ZigOS token call returned %s", response.status_code)
        raise HTTPException(401, message)
    payload = response.json()
    user = user_for_token(payload["access_token"])
    if user is None:
        raise HTTPException(401, "We couldn't confirm who you are. Sign in again.")
    if user.job_title == "no-access":
        raise HTTPException(403, "You don't have access to Cost Management yet. Ask an admin for access.")
    return {"access_token": payload["access_token"], "refresh_token": payload.get("refresh_token"),
            "expires_in": payload.get("expires_in", 3600), "user": asdict(user)}


@router.post("/zigos/exchange-code")
def exchange_code(body: CodeInput):
    if mode() != "zigos":
        raise HTTPException(400, "Sign-in isn't configured.")
    if not body.code.strip():
        raise HTTPException(400, "The sign-in link is missing its code. Sign in again.")
    try:
        response = _zigos("POST", "auth/sso/exchange-code", json={"code": body.code.strip(), "app_slug": slug()})
    except httpx.HTTPError:
        log.exception("ZigOS exchange-code call failed")
        raise HTTPException(503, "Sign-in service is unavailable. Try again in a minute.")
    return _tokens(response, "That sign-in link has expired. Sign in again.")


@router.post("/refresh")
def refresh(body: RefreshInput):
    if mode() != "zigos":
        raise HTTPException(400, "Sign-in isn't configured.")
    try:
        response = _zigos("POST", "auth/refresh", json={"refresh_token": body.refresh_token})
    except httpx.HTTPError:
        log.exception("ZigOS refresh call failed")
        raise HTTPException(503, "Sign-in service is unavailable. Try again in a minute.")
    return _tokens(response, "Your session has ended. Sign in again.")


@router.get("/callback", include_in_schema=False)
def callback():
    """ZigOS returns here; the single-page app reads ?code= and finishes sign-in."""
    index = Path(__file__).resolve().parents[1] / "frontend" / "dist" / "index.html"
    if not index.exists():
        raise HTTPException(404, "Frontend isn't built.")
    return FileResponse(index)
