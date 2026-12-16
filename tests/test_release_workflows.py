import json
import os
from contextlib import nullcontext
from datetime import date
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend import auth, database, risks, teams_delivery
from backend.connectors.software import _claude, _microsoft, _devops
from backend.database import Base, get_db
from backend.main import app
from backend.ingest import import_records
from backend.models import Budget, ChargeLine, Provider, RiskRecord, SessionTicket, Subscription, SubscriptionEvent
from backend.operational import state_record
from backend.schemas import ChargeInput, ImportInput
from forecasting.azure_billing import BillingStore, DailyCost, PostgresBillingStore
from forecasting.data import Scope

ORIGIN = "https://cost-management.test"
APP_SLUG = "cost-mgmt-monitoring"
OWNER_ID = "10000000-0000-4000-8000-000000000076"


@pytest.fixture
def authenticated_test(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)

    def use_db():
        with Session(engine) as db:
            yield db

    monkeypatch.setenv("ZIG_PUBLIC_ORIGIN", ORIGIN)
    monkeypatch.setenv("ZIGOS_API_BASE_URL", "https://zigos-api.test/api/v1")
    monkeypatch.setenv("ZIGOS_FRONTEND_BASE_URL", "https://zigos.test")
    monkeypatch.setenv("ZIGOS_APP_SLUG", APP_SLUG)
    monkeypatch.setenv("ZIG_SESSION_KEY", Fernet.generate_key().decode())
    monkeypatch.setitem(app.dependency_overrides, get_db, use_db)
    try:
        yield TestClient(app, base_url=ORIGIN), engine
    finally:
        engine.dispose()


def _handoff(client):
    login = client.get("/api/auth/login", follow_redirects=False)
    query = parse_qs(urlsplit(login.headers["location"]).query)
    callback = urlsplit(query["return_url"][0])
    assert query["app"] == [APP_SLUG] and callback.path == "/auth/callback"
    return {"app": APP_SLUG, "code": "one-time-code", "state": parse_qs(callback.query)["state"][0]}


def _profile(action, resource, slug=APP_SLUG):
    return {"id": "zig-user-id", "name": "Test User", "is_active": True, "entra_object_id": OWNER_ID,
            "app_roles": [{"role": {"app_slug": slug, "permissions": [
                {"app_slug": slug, "action": action, "resource": resource},
            ]}}]}


def test_zigos_handoff_binding_permissions_and_logout(authenticated_test, monkeypatch):
    client, engine = authenticated_test
    monkeypatch.setenv("ZIG_ALLOW_LIVE_SUBSCRIPTION_WRITES", "1")
    calls = []
    profile = _profile("manage", "owned_records")

    def upstream(_settings, method, path, **kwargs):
        calls.append((method, path))
        if method == "POST":
            assert kwargs["json"] == {"code": "one-time-code", "app_slug": APP_SLUG}
            return {"access_token": "test-upstream-token"}
        assert kwargs["headers"] == {"Authorization": "Bearer test-upstream-token"}
        return profile

    monkeypatch.setattr(auth, "_upstream", upstream)
    with Session(engine) as db:
        provider = Provider(name="Microsoft")
        db.add_all([Subscription(name="Assigned", owner_subject=OWNER_ID, provider=provider),
                    Subscription(name="Different scope", owner_subject=str(uuid4()), provider=provider)])
        db.commit()
    assert client.get("/subscriptions").status_code == 401
    payload = _handoff(client)
    endpoint = "/api/auth/zigos/exchange-code"
    headers = {"Origin": ORIGIN}
    assert client.post(endpoint, json=payload, headers={"Origin": "https://unapproved.test"}).status_code == 403
    assert client.post(endpoint, json={**payload, "state": "wrong"}, headers=headers).status_code == 401
    assert client.post(endpoint, json={**payload, "app": "other-app"}, headers=headers).status_code == 401
    assert calls == []
    result = client.post(endpoint, json=payload, headers=headers)
    assert result.json()["scopes"] == ["owned"]
    assert "Secure" in result.headers["set-cookie"] and "HttpOnly" in result.headers["set-cookie"]
    assert "test-upstream-token" not in result.text
    with Session(engine) as db:
        assert db.scalar(select(SessionTicket.secret)) != "test-upstream-token"
    assert client.post(endpoint, json=payload, headers=headers).status_code == 401
    assigned = client.get("/subscriptions").json()
    assert [row["name"] for row in assigned] == ["Assigned"]
    row_id = assigned[0]["id"]
    assert client.get("/costs/summary").status_code == 403
    assert client.get(f"/subscriptions/{row_id + 1}/history").status_code == 404
    response = client.put(f"/subscriptions/{row_id}", headers=headers, json={
        "provider": "Microsoft", "name": "Assigned", "category": "Productivity", "reminder_days": 14,
    })
    assert response.status_code == 200 and response.json()["reminder_days"] == 14
    with Session(engine) as db:
        assert db.scalar(select(SubscriptionEvent.actor)) == "Test User (zig-user-id)"
    assert client.put(f"/subscriptions/{row_id}", headers=headers, json={
        "provider": "Microsoft", "name": "Assigned", "owner_subject": str(uuid4()),
    }).status_code == 403
    profile["is_active"] = False
    assert client.get("/subscriptions").status_code == 403
    assert client.post("/api/auth/logout", headers=headers).status_code == 200
    assert client.get("/api/auth/me").status_code == 401


def test_workspace_refuses_a_database_with_sample_rows(authenticated_test, monkeypatch):
    _, engine = authenticated_test
    monkeypatch.setattr(database, "SessionLocal", lambda: Session(engine))
    monkeypatch.setenv("ZIG_EXTERNAL_WORKER", "1")

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200

    with Session(engine) as db:
        db.add(Budget(name="Fixture", monthly_limit=25, currency="USD", synthetic=True))
        db.commit()
    with pytest.raises(RuntimeError, match="database contains synthetic budgets"):
        with TestClient(app):
            pass


def test_local_access_preserves_live_data_and_rejects_remote_requests(authenticated_test, monkeypatch):
    monkeypatch.setenv("ZIG_LOCAL_ACCESS", "1")
    monkeypatch.setenv("ZIG_ALLOW_LIVE_SUBSCRIPTION_WRITES", "1")
    local_origin = "http://127.0.0.1:8002"
    local = TestClient(app, base_url=local_origin, client=("127.0.0.1", 50000))

    assert local.get("/api/auth/mode").json() == {"data_mode": "live", "sign_in_required": False}
    assert local.get("/api/auth/me").json()["id"] == "local-operator"
    assert local.get("/costs/summary").status_code == 200
    assert local.get("/api/auth/login", follow_redirects=False).headers["location"] == "/"
    assert local.post("/renewals/check", headers={"Origin": local_origin}).status_code == 200
    assert local.post("/renewals/check").status_code == 403
    for headers in (
        {"Origin": "https://elsewhere.test"}, {"Host": "elsewhere.test:8002"},
        {"Sec-Fetch-Site": "cross-site"}, {"X-Forwarded-For": "127.0.0.1"},
    ):
        assert local.get("/costs/summary", headers=headers).status_code == 403

    remote = TestClient(app, base_url=local_origin, client=("192.0.2.25", 50000))
    assert remote.get("/costs/summary").status_code == 403
    monkeypatch.setenv("ZIG_HOSTED", "1")
    assert local.get("/api/auth/mode").json()["sign_in_required"] is True
    assert local.get("/costs/summary").status_code == 401


def test_permissions_from_another_app_are_denied():
    with pytest.raises(HTTPException) as denied:
        auth._profile(_profile("read", "workspace", "payroll"), APP_SLUG)
    assert denied.value.status_code == 403


def test_manager_cannot_export_workspace_or_owner_allocation(authenticated_test, monkeypatch):
    client, _ = authenticated_test
    monkeypatch.setattr(auth, "_upstream", lambda _config, method, *_args, **_kwargs:
                        {"access_token": "manager"} if method == "POST" else _profile("read", "department_costs"))
    monkeypatch.setenv("ZIGOS_DEPARTMENT_ASSIGNMENTS", '{"zig-user-id":["Operations"]}')
    assert client.post("/api/auth/zigos/exchange-code", json=_handoff(client), headers={"Origin": ORIGIN}).status_code == 200
    assert client.get("/costs/allocation?dimension=department").json()["groups"] == []
    assert client.get("/costs/allocation.csv?dimension=owner").status_code == 403
    assert client.get("/costs/allocation.csv?dimension=department").status_code == 200


def test_risk_decision_is_versioned(authenticated_test, monkeypatch):
    client, engine = authenticated_test
    monkeypatch.setattr(auth, "_upstream", lambda _config, method, *_args, **_kwargs:
                        {"access_token": "finance"} if method == "POST" else _profile("manage", "subscriptions"))
    assert client.post("/api/auth/zigos/exchange-code", json=_handoff(client), headers={"Origin": ORIGIN}).status_code == 200
    with Session(engine) as db:
        row = RiskRecord(id="test-risk", kind="azure_budget", evidence={"budget": 500, "month_end": 700})
        db.add(row)
        db.commit()
    payload = {"version": 1, "decision": "follow_up", "reason": "Check reported storage charges."}
    result = client.put("/intelligence/risks/test-risk/decision", json=payload, headers={"Origin": ORIGIN})
    assert result.status_code == 200
    assert result.json()["history"][0]["evidence"] == {"budget": 500, "month_end": 700}
    assert client.put("/intelligence/risks/test-risk/decision", json=payload, headers={"Origin": ORIGIN}).status_code == 409


def test_azure_risk_review_uses_scoped_resource_billing(authenticated_test, workspace_user, tmp_path, monkeypatch):
    client, engine = authenticated_test
    store = BillingStore(tmp_path / "review-billing.db")
    monkeypatch.setattr(risks, "billing_store", store)
    monkeypatch.setattr(risks, "state_record", lambda *args, **kwargs: nullcontext({}))
    start, cutoff, later = date(2026, 12, 1), date(2026, 12, 13), date(2026, 12, 14)
    prefix = "/subscriptions/approved/resourcegroups/target/providers/"
    app_service = prefix + "microsoft.web/sites/internal-app"
    storage = prefix + "microsoft.storage/storageaccounts/internal-store"
    store.record("approved", "Approved", start, date(2026, 12, 15), 1, "collected", [
        DailyCost(start, "target", app_service, "USD", Decimal("60.25")),
        DailyCost(cutoff, "target", app_service, "USD", Decimal("54.25")),
        DailyCost(cutoff, "target", storage, "USD", Decimal("21.20")),
        DailyCost(cutoff, "target", "", "USD", Decimal("5")),
        DailyCost(later, "target", app_service, "USD", Decimal("500")),
        DailyCost(cutoff, "other-group", "", "USD", Decimal("500")),
        DailyCost(cutoff, "target", storage, "ZAR", Decimal("500")),
    ])
    store.record("other", "Other", start, later, 1, "collected", [DailyCost(cutoff, "target", "", "USD", Decimal("500"))])
    with Session(engine) as db:
        db.add(RiskRecord(id="cost-risk", kind="azure_budget", evidence={
            "currency": "USD", "budget": 200, "month_end": 300, "resource_group": "Target", "subscription_id": "Approved",
            "cost_data_through": cutoff.isoformat(),
        }))
        db.commit()

    url = "/intelligence/risks/cost-risk/brief"
    monkeypatch.delenv("AZURE_OPENAI_API_KEY", raising=False)
    fallback = client.get(url).json()
    assert fallback["status"] == "evidence"
    breakdown = fallback["costs"]
    assert breakdown["total"] == 140.7 and breakdown["unallocated"] == 5
    assert [(item["name"], item["amount"]) for item in breakdown["resources"]] == [("internal-app", 114.5), ("internal-store", 21.2)]
    assert [item["resource"] for item in fallback["recommendations"]] == [0, 1]

    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://test.openai.azure.com")
    monkeypatch.setenv("AZURE_OPENAI_CHAT_DEPLOYMENT", "test-model")

    def review(url, **request):
        prompt = json.loads(request["json"]["input"])
        assert prompt["output_format"] == "JSON object"
        assert [item["reported_cost"] for item in prompt["charges"]] == [114.5, 21.2]
        assert "internal-app" not in request["json"]["input"] and "internal-store" not in request["json"]["input"]
        response = {"action": "owner", "recommendations": [{"resource": 0, "action": "activity"}]}
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"output": [{"content": [{"type": "output_text", "text": json.dumps(response)}]}]})

    monkeypatch.setattr(risks.httpx, "post", review)
    generated = client.get(url).json()
    assert generated["status"] == "ready" and generated["costs"] == breakdown
    assert "Azure Monitor" in generated["recommendations"][0]["action"]


def test_claude_usage_and_costs_use_pagination_and_cents(monkeypatch):
    monkeypatch.setattr("backend.connectors.software.configuration", lambda _source: ({"analytics_key": "test-key"}, {}))
    start, end = date(2026, 12, 1), date(2026, 12, 3)

    def provider(request):
        assert request.headers["anthropic-beta"] == "analytics-usage-cost-2026-08-24"
        second = request.url.params.get("page") == "two"
        row = {"starting_at": "2026-12-02T00:00:00Z" if second else "2026-12-01T00:00:00Z",
               "group": {"workspace_id": "test-workspace"}}
        if request.url.path.endswith("/cost"):
            row["cost"] = {"amount": "123.456000", "currency": "USD"}
        else:
            row["usage"] = {"total_tokens": 15}
        return httpx.Response(200, json={"data": [row], "has_more": not second, "next_page": None if second else "two"})

    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        report, costs, usage = _claude(client, start, end)
    assert report["tokens"] == 30 and len(usage) == len(costs) == 2
    assert all(row.amount == Decimal("1.23456") for row in costs)
    assert costs[0].source_key != costs[1].source_key


def test_microsoft_uses_activity_report_without_sending_token_to_download_host(monkeypatch):
    monkeypatch.setattr("backend.connectors.software.graph_token", lambda: "graph-test-token")

    def graph(request):
        if request.url.host == "reports.office.com":
            assert "Authorization" not in request.headers
            return httpx.Response(200, text="Report Refresh Date,Is Deleted,Teams Last Activity Date,Assigned Products\n"
                                  "2026-12-02,False,2026-12-01,Microsoft 365 Business Basic\n")
        if "/subscribedSkus" in request.url.path:
            return httpx.Response(200, json={"value": [{"id": "sku", "skuPartNumber": "O365_BUSINESS_ESSENTIALS",
                                  "prepaidUnits": {"enabled": 4}, "consumedUnits": 2, "capabilityStatus": "Enabled"}]})
        return httpx.Response(302, headers={"Location": "https://reports.office.com/download/test"})

    with httpx.Client(transport=httpx.MockTransport(graph)) as client:
        report, _, _ = _microsoft(client, date(2026, 12, 1), date(2026, 12, 3))
    assert report["seats"][0]["active"] == 1
    assert report["seats"][0]["assigned"] == 2


def test_devops_paginates_and_deduplicates_members(monkeypatch):
    monkeypatch.setattr("backend.connectors.software.configuration", lambda _source: ({"organization": "zig-staging"}, {}))
    monkeypatch.setattr("backend.connectors.software.service_token", lambda _audience: "devops-test-token")
    member = {"id": "test-user", "lastAccessedDate": "2026-12-01T01:00:00Z",
              "accessLevel": {"accountLicenseType": "express", "licenseDisplayName": "Basic", "status": "active"}}

    def devops(request):
        assert request.url.host == "vsaex.dev.azure.com"
        cursor = request.url.params.get("continuationToken")
        return httpx.Response(200, json={"items": [member], "continuationToken": None if cursor else "next"})

    with httpx.Client(transport=httpx.MockTransport(devops)) as client:
        snapshot, _, _ = _devops(client, date(2026, 12, 1), date(2026, 12, 3))
    assert snapshot["seats"][0]["active"] == snapshot["seats"][0]["assigned"] == 1


def test_teams_workflow_acceptance_and_delivery_are_distinct(monkeypatch):
    monkeypatch.setattr(teams_delivery, "service_token", lambda _audience: "workflow-token")
    responses = iter([httpx.Response(202), httpx.Response(200, json={"delivery_id": "notice", "message_id": "posted"}),
                      httpx.Response(503)])
    with httpx.Client(transport=httpx.MockTransport(lambda _request: next(responses))) as client:
        results = [teams_delivery._send(client, "https://workflow.test", {"delivery_id": "notice"}) for _ in range(3)]
    assert [status for status, _ in results] == ["accepted", "delivered", "unknown"]


def test_verified_invoice_replacement_is_explicit_and_idempotent(authenticated_test, monkeypatch):
    client, engine = authenticated_test
    monkeypatch.setattr(auth, "_upstream", lambda _config, method, *_args, **_kwargs:
                        {"access_token": "operator"} if method == "POST" else _profile("manage", "integrations"))
    origin = {"Origin": ORIGIN}
    assert client.post("/api/auth/zigos/exchange-code", json=_handoff(client), headers=origin).status_code == 200
    with Session(engine) as db:
        import_records(db, ImportInput(source="claude-scheduled", records=[
            ChargeInput(provider="Claude", usage_date=date(2026, 12, 1), source_key="provisional",
                        amount=10, currency="USD", resource_external_id="project-a"),
            ChargeInput(provider="Claude", usage_date=date(2026, 12, 1), source_key="other-project",
                        amount=15, currency="USD", resource_external_id="project-b"),
        ]))
    csv = ("provider,date,amount,currency,charge_type,source_key,invoice_id,resource_external_id\n"
           "Claude,2026-12-01,11.25,USD,usage,verified-line,INV-TEST,project-a\n")
    endpoint = "/integrations/invoices"
    assert client.post(endpoint, headers=origin, json={"csv": csv}).json()["provisional_overlap"] == 1
    assert client.post(endpoint, headers=origin, json={"csv": csv, "preview": False}).status_code == 409
    assert client.post(endpoint, headers=origin, json={"csv": csv, "preview": False, "reconcile": True}).status_code == 200
    assert client.post(endpoint, headers=origin, json={"csv": csv, "preview": False}).json()["unchanged"] == 1
    with Session(engine) as db:
        assert set(db.scalars(select(ChargeLine.source_key))) == {"verified-line", "other-project"}


@pytest.mark.skipif(os.getenv("ZIG_TEST_POSTGRES") != "1", reason="requires a disposable migrated PostgreSQL database")
def test_postgres_scan_state_and_billing_transactions(tmp_path):
    key = str(uuid4())
    with state_record(key, update=True) as state:
        state["attempt"] = {"started_at": "2026-12-01", "status": "queued"}
    with state_record(key) as state:
        assert state["attempt"]["status"] == "queued"
    store = PostgresBillingStore(tmp_path / "costs.sqlite3")
    first, stop = date(2026, 12, 1), date(2026, 12, 3)
    rows = [DailyCost(first, "group", "", "USD", Decimal("1.25"))]
    store.record(key, "Staging fixture", first, stop, 2, "collected", rows)
    store.record(key, "Staging fixture", first, stop, 1, "collected", [])
    assert store.previous(key)["attempted"] == 2
    result, covered = store.period_snapshot([key], first, stop)
    assert result[0]["totals"] == {"USD": "1.25"}
    assert covered[key] == {"2026-12-01", "2026-12-02"}
    assert store.resource_group_charges(Scope(key, "group", "USD"), first, stop) == ({"": Decimal("1.25")}, first)
    assert "Staging fixture" in store.write_csv([key], first, stop).read_text(encoding="utf-8")
