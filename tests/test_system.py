from datetime import date, timedelta
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, get_db
from backend.main import app
from backend.models import ChargeLine, Provider, Resource, Subscription
from backend import workspace_spend
from backend.workspace_spend import summarize_spend, summarize_spend_chart
from forecasting.azure_billing import BillingStore, DailyCost


def client_with_db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)

    def override():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = override
    return TestClient(app), factory


def test_financial_calculation(workspace_user):
    client, factory = client_with_db()
    try:
        with factory() as db:
            insert_cost_fixture(db)
        summary = client.get("/costs/summary?as_of=2026-12-03").json()
        forecast = client.get("/forecasts?as_of=2026-12-03").json()
        assert summary["as_of"] == "2026-12-03"
        assert summary["month_to_date"] > 0
        assert forecast["known_future_fixed"] == 80.0
        assert forecast["estimate"] > summary["month_to_date"]
        assert forecast["lower"] <= forecast["estimate"] <= forecast["upper"]
        assert any(row["resource_id"] == "vm-idle-01" for row in client.get("/recommendations?as_of=2026-12-03").json())
        assert any(row["date"] == "2026-11-24" for row in client.get("/anomalies?as_of=2026-12-03").json())
        assert client.get("/forecasts?as_of=2026-12-10").json()["data_stale"] is True
    finally:
        app.dependency_overrides.clear()


def test_register_renewal_and_resolve_flags(workspace_user, monkeypatch):
    monkeypatch.setenv("ZIG_ALLOW_LIVE_SUBSCRIPTION_WRITES", "1")
    client, factory = client_with_db()
    try:
        due = (date.today() + timedelta(days=5)).isoformat()
        payload = {"provider": "Microsoft", "name": "Azure DevOps", "owner": "Platform",
                   "category": "Developer tools", "status": "active", "renewal_date": due,
                   "reminder_days": 7, "billing_cycle": "annual", "pricing_basis": "per_seat",
                   "seats": 5, "recurring_amount": "72"}
        assert client.post("/subscriptions", json={**payload, "seats": None}).status_code == 422
        assert client.post("/subscriptions", json={**payload, "owner": " "}).status_code == 422
        response = client.post("/subscriptions", json=payload)
        assert response.status_code == 201
        row = response.json()
        assert row["monthly_amount"] == 30 and row["annual_amount"] == 360 and row["flags"] == []
        detail = f"/subscriptions/{row['id']}"
        assert client.get("/renewals/inbox").json()[0]["details"]["cost"] == 360
        assert client.post("/renewals/check").json() == {"published": 0}
        assert client.post(f"{detail}/decision", json={"decision": "renew", "renewal_date": due}).json()["renewal_status"] == "decided"
        later = (date.today() + timedelta(days=100)).isoformat()
        with factory() as db:
            record = db.get(Subscription, row["id"])
            record.owner = None
            record.reviewed_at = date.today() - timedelta(days=1000)
            db.commit()
        assert "Missing owner" in client.get("/subscriptions").json()[0]["flags"]
        assert len(client.get("/subscriptions").json()[0]["flags"]) == 2
        change = client.put(detail, json={**payload, "renewal_date": later}).json()
        assert change["flags"] == [] and change["renewal_decision"] is None
        assert client.post(f"{detail}/decision", json={"decision": "cancel", "renewal_date": due}).status_code == 409
        history = client.get(f"{detail}/history").json()
        assert {item["kind"] for item in history} == {"created", "reminder", "decision", "updated"}
    finally:
        app.dependency_overrides.clear()


def test_import_is_idempotent_and_keeps_currencies_separate(workspace_user, monkeypatch):
    monkeypatch.setenv("ZIG_ALLOW_LIVE_API_WRITES", "1")
    client, _ = client_with_db()
    try:
        payload = {"source": "test-csv", "records": [
            {"provider": "Azure", "source_key": "invoice-1:line-1", "usage_date": "2026-12-01", "amount": "10.50", "currency": "USD", "resource_external_id": "vm-123"},
            {"provider": "SaaS", "source_key": "invoice-1:line-1", "usage_date": "2026-12-01", "amount": "20.00", "currency": "EUR", "charge_type": "recurring"},
        ]}
        first = client.post("/imports", json=payload)
        second = client.post("/imports", json=payload)
        assert first.status_code == 200, first.text
        assert first.json()["records_inserted"] == 2
        assert second.json()["records_inserted"] == 0
        assert second.json()["unchanged"] == 2
        assert client.get("/costs/summary?currency=USD&as_of=2026-12-02").json()["month_to_date"] == 10.5
        assert client.get("/costs/summary?currency=EUR&as_of=2026-12-02").json()["month_to_date"] == 20.0
        assert client.get("/resources").json()[0]["owner"] is None
        changed = {**payload, "records": [{**payload["records"][0], "amount": "11.50"}]}
        correction = client.post("/imports", json=changed)
        assert correction.json()["records_updated"] == 1
        assert client.get("/costs/summary?currency=USD&as_of=2026-12-02").json()["month_to_date"] == 11.5
    finally:
        app.dependency_overrides.clear()


def insert_cost_fixture(db):
    azure = Provider(name="Azure")
    resource = Resource(provider=azure, name="Idle VM", external_id="vm-idle-01", kind="vm", utilization_pct=3)
    db.add_all([resource, Subscription(provider=azure, name="Support", status="active", recurring_amount=Decimal(80),
                                       renewal_date=date(2026, 11, 18))])
    db.flush()
    for offset in range(55):
        day = date(2026, 10, 10) + timedelta(days=offset)
        db.add(ChargeLine(provider_id=azure.id, resource_id=resource.id, usage_date=day, source_key=f"usage:{day}",
                          source="test", amount=Decimal(30 if day == date(2026, 11, 24) else 10), currency="USD"))
    db.add(ChargeLine(provider_id=azure.id, usage_date=date(2026, 11, 18), source_key="fixed:november",
                      source="test", amount=Decimal(80), currency="USD", charge_type="recurring"))
    db.commit()


def test_fixed_charge_occurs_once_on_billing_date(workspace_user):
    client, factory = client_with_db()
    try:
        with factory() as db:
            insert_cost_fixture(db)
        before = client.get("/costs/summary?as_of=2026-11-17").json()
        after = client.get("/costs/summary?as_of=2026-11-18").json()
        assert after["month_to_date"] - before["month_to_date"] > 80
        forecast = client.get("/forecasts?as_of=2026-11-18").json()
        assert forecast["known_future_fixed"] == 0
    finally:
        app.dependency_overrides.clear()


def test_live_overview_uses_azure_coverage_before_imports_and_keeps_other_currencies(tmp_path):
    _, factory = client_with_db()
    try:
        first = date(2026, 12, 1)
        cached_through = first + timedelta(days=2)
        end = first + timedelta(days=3)
        bill = BillingStore(tmp_path / "billing.sqlite3")
        bill.record("azure-a", "Engineering", first, cached_through, 100, "collected",
                    [DailyCost(first, "project", "", "USD", Decimal("12.25"))])
        coverage, covered = bill.period_snapshot(["azure-a"], first, end)
        with factory() as db:
            azure, saas = Provider(name="Azure"), Provider(name="OpenAI")
            account = Subscription(name="Engineering", provider=azure, external_account_id="azure-a")
            db.add_all([account, saas]); db.flush()
            for index, (provider, subscription, day, amount, code, synthetic) in enumerate([
                (azure, account.id, first, "99", "USD", False),
                (azure, account.id, first + timedelta(days=1), "99", "USD", False),
                (azure, account.id, cached_through, "3.75", "USD", False),
                (saas, None, cached_through, "20", "EUR", False),
                (saas, None, cached_through, "999", "USD", True),
                (saas, None, end, "999", "USD", False),
            ]):
                db.add(ChargeLine(provider_id=provider.id, subscription_id=subscription, usage_date=day,
                                  source_key=f"invoice:{index}", source="test", amount=Decimal(amount),
                                  currency=code, synthetic=synthetic))
            db.commit()
            result = summarize_spend(db, end, accounts={"azure-a": "Engineering", "azure-b": "Unbilled"},
                                     coverage=coverage, covered=covered)
        azure_a, azure_b, openai = result["sources"]
        assert azure_a["costs"] == {"USD": {"amount": Decimal(16), "through": "2026-12-03"}}
        assert azure_b["subscription"] == "Unbilled" and azure_b["costs"] == {}
        assert openai["costs"] == {"EUR": {"amount": Decimal(20), "through": "2026-12-03"}}
    finally:
        app.dependency_overrides.clear()


def test_live_spend_chart_keeps_resource_dimensions_and_excludes_duplicate_imports(tmp_path, monkeypatch):
    _, factory = client_with_db()
    try:
        first = date(2026, 12, 1)
        next_day = first + timedelta(days=1)
        end = first + timedelta(days=2)
        resource_id = "/subscriptions/azure-a/resourcegroups/dev/providers/microsoft.storage/storageaccounts/store"
        bill = BillingStore(tmp_path / "chart-billing.sqlite3")
        monkeypatch.setattr(workspace_spend, "billing_store", bill)
        bill.record("azure-a", "Engineering", first, next_day, 100, "collected", [
            DailyCost(first, "dev", resource_id, "USD", Decimal("30.25")),
            DailyCost(first, "dev", "", "USD", Decimal("-5")),
            DailyCost(first, "dev", resource_id, "EUR", Decimal("500")),
        ])
        bill.record("azure-b", "Other", first, next_day, 101, "collected", [DailyCost(first, "dev", "", "USD", Decimal("150"))])
        with factory() as db:
            provider = Provider(name="Azure")
            account = Subscription(name="Engineering", provider=provider, external_account_id="azure-a")
            resource = Resource(provider=provider, name="Store", external_id=resource_id,
                                kind="Microsoft.Storage/storageAccounts", location="centralus")
            db.add_all([account, resource]); db.flush()
            for day, amount in [(first, "100"), (next_day, "4.75")]:
                db.add(ChargeLine(provider_id=provider.id, subscription_id=account.id, resource_id=resource.id, usage_date=day,
                                  source_key=day.isoformat(), source="test", amount=Decimal(amount), currency="USD"))
            db.commit()
            filters = {"currency": "USD", "provider": "Azure", "subscription": "azure-a",
                       "accounts": {"azure-a": "Engineering", "azure-b": "Other"}}
            location = summarize_spend_chart(db, first, end, dimension="location", **filters)["series"]
            service = summarize_spend_chart(db, first, end, dimension="service", **filters)["series"]
            resource_chart = summarize_spend_chart(db, first, end, dimension="resource", **filters)["series"]
            monitor = workspace_spend.summarize_azure_resource_spend(db, first, end, currency="USD", accounts=filters["accounts"])
        assert [(row["name"], row["total"]) for row in location] == [("centralus", 35), ("Location unavailable", -5)]
        assert location[0]["daily"] == {first.isoformat(): 30.25, next_day.isoformat(): 4.75}
        assert service[0]["name"] == "Storage"
        assert resource_chart[0]["name"] == "Store" and resource_chart[0]["detail"] == "dev"
        assert sum(row["total"] for row in monitor["rows"]) == 180
        resource = next(row for row in monitor["rows"] if row["resource_id"])
        assert (resource["name"], resource["resource_group"], resource["subscription"], resource["service"], resource["region"]) == (
            "Store", "dev", "Engineering", "Storage", "centralus")
        assert resource["total"] == 35 and resource["last_reported_date"] == next_day.isoformat()
        assert resource["sources"] == ["cost_management", "imported"]
        assert [(row["subscription"], row["total"]) for row in monitor["rows"] if not row["resource_id"]] == [
            ("Other", 150), ("Engineering", -5)]
    finally:
        app.dependency_overrides.clear()


def test_live_registry_supports_metered_and_unpriced_plans_with_narrow_write_access(monkeypatch, workspace_user):
    monkeypatch.delenv("ZIG_ALLOW_LIVE_API_WRITES", raising=False)
    monkeypatch.delenv("ZIG_ALLOW_LIVE_SUBSCRIPTION_WRITES", raising=False)
    monkeypatch.delenv("ZIG_ALLOW_LIVE_BUDGET_WRITES", raising=False)
    client, _ = client_with_db()
    try:
        payload = {"provider": "OpenAI", "name": "OpenAI API", "owner": "Platform", "pricing_basis": "usage_based",
                   "status": "active", "category": "AI services"}
        assert client.post("/subscriptions", json=payload).status_code == 403
        monkeypatch.setenv("ZIG_ALLOW_LIVE_SUBSCRIPTION_WRITES", "1")
        assert client.post("/subscriptions", json={**payload, "recurring_amount": 25}).status_code == 422
        created = client.post("/subscriptions", json=payload)
        assert created.status_code == 201
        assert created.json()["monthly_amount"] is None and "Missing cost" not in created.json()["flags"]
        microsoft = client.post("/subscriptions", json={**payload, "provider": "Microsoft", "name": "Microsoft 365",
                                                       "pricing_basis": "per_seat", "seats": 5})
        assert microsoft.status_code == 201 and "Missing cost" in microsoft.json()["flags"]
        assert len(client.get("/subscriptions").json()) == 2
        assert client.post("/budgets", json={"monthly_limit": 500, "currency": "USD"}).status_code == 403
    finally:
        app.dependency_overrides.clear()

