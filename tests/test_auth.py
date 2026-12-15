import httpx
import pytest

from backend import auth
from test_system import client_with_db

SLUG = "cost-management"


def profile(email, *, app_role=None, admin=False, active=True):
    roles = [{"app_slug": SLUG, "role": {"name": app_role, "is_app_admin": admin, "permissions": []}}] if app_role else []
    return {"id": email, "first_name": email.split("@")[0].title(), "last_name": "", "email": email,
            "is_active": active, "app_roles": roles, "accessible_apps": [SLUG] if app_role else []}


PROFILES = {
    "viewer-token": profile("vera@thezig.io", app_role="Viewer"),
    "finance-token": profile("fin@thezig.io", app_role="Finance"),
    "admin-token": profile("ada@thezig.io", app_role="Cost Admin", admin=True),
    "outsider-token": profile("out@thezig.io"),
}


@pytest.fixture
def zigos(monkeypatch):
    monkeypatch.setenv("ZIGOS_API_BASE", "https://zigos.test/api/v1")
    monkeypatch.setenv("ZIGOS_BASE_URL", "https://login.zigos.test")
    auth._profiles.clear()

    def fake(method, path, token=None, json=None):
        request = httpx.Request(method, f"https://zigos.test/{path}")
        if path == "users/me":
            return httpx.Response(200, json=PROFILES[token], request=request) if token in PROFILES else httpx.Response(401, request=request)
        if path == "auth/sso/exchange-code":
            return httpx.Response(200, json={"access_token": json["code"]}, request=request) if json["code"] in PROFILES else httpx.Response(400, request=request)
        raise AssertionError(path)

    monkeypatch.setattr(auth, "_zigos", fake)
    client, factory = client_with_db()
    yield client
    auth._profiles.clear()


def as_(token):
    return {"Authorization": f"Bearer {token}"}


def new_subscription(client, owner="Vera"):
    return client.post("/subscriptions", headers=as_("finance-token"), json={
        "provider": "Fireflies", "name": "Pro", "owner": owner, "category": "Meetings", "status": "active",
        "recurring_amount": "10", "start_date": "2026-11-01"}).json()


def test_role_mapping_fails_closed():
    assert auth.role_for(PROFILES["admin-token"]) == "admin"
    assert auth.role_for(PROFILES["finance-token"]) == "finance"
    assert auth.role_for(PROFILES["viewer-token"]) == "viewer"
    assert auth.role_for(PROFILES["outsider-token"]) is None
    assert auth.role_for({**PROFILES["admin-token"], "is_active": False}) is None
    assert auth.role_for({**PROFILES["outsider-token"], "is_super_admin": True}) == "admin"


def test_api_needs_a_valid_token_and_a_role(zigos):
    assert zigos.get("/subscriptions").status_code == 401
    assert zigos.get("/subscriptions", headers=as_("expired")).status_code == 401
    denied = zigos.get("/subscriptions", headers=as_("outsider-token"))
    assert denied.status_code == 403 and "access" in denied.json()["detail"]
    assert zigos.get("/subscriptions", headers=as_("viewer-token")).status_code == 200
    assert zigos.get("/health").status_code == 200
    assert zigos.get("/auth/config").json()["login_url"].startswith("https://login.zigos.test/login?app=cost-management")


def test_roles_limit_writes(zigos):
    row = new_subscription(zigos, owner="Someone else")
    assert row["id"]
    assert zigos.post("/subscriptions", headers=as_("viewer-token"), json={}).status_code == 403
    assert zigos.patch(f"/subscriptions/{row['id']}", headers=as_("viewer-token"), json={"reminder_days": 7}).status_code == 403
    assert zigos.post("/m365/sync", headers=as_("finance-token")).status_code == 403
    meta = zigos.get("/meta", headers=as_("viewer-token")).json()
    assert meta["role"] == "viewer" and meta["can_edit"] is False


def test_owner_can_change_their_own_row_but_not_its_price(zigos):
    row = new_subscription(zigos, owner="vera@thezig.io")
    ok = zigos.patch(f"/subscriptions/{row['id']}", headers=as_("viewer-token"), json={"reminder_days": 14})
    assert ok.status_code == 200 and ok.json()["reminder_days"] == 14
    price = zigos.patch(f"/subscriptions/{row['id']}", headers=as_("viewer-token"), json={"recurring_amount": "1"})
    assert price.status_code == 403


def test_exchange_code_returns_tokens_and_user(zigos):
    signed_in = zigos.post("/auth/zigos/exchange-code", json={"code": "finance-token"}).json()
    assert signed_in["access_token"] == "finance-token" and signed_in["user"]["role"] == "finance"
    assert zigos.post("/auth/zigos/exchange-code", json={"code": "outsider-token"}).status_code == 403
    assert zigos.post("/auth/zigos/exchange-code", json={"code": "nope"}).status_code == 401


def test_live_mode_without_zigos_refuses(monkeypatch):
    monkeypatch.delenv("ZIGOS_API_BASE", raising=False)
    monkeypatch.delenv("ZIG_AUTH_LOCAL", raising=False)
    monkeypatch.setattr(auth, "DATA_MODE", "live")
    client, _ = client_with_db()
    response = client.get("/subscriptions")
    assert response.status_code == 503 and "Sign-in isn't configured" in response.json()["detail"]
