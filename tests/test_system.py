from datetime import date, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, get_db
from backend.main import app
from backend.models import ChargeLine, Subscription
from backend.seed import seed


def client_with_db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)

    def override():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = override
    return TestClient(app), factory


def test_seed_and_financial_calculation():
    client, factory = client_with_db()
    try:
        with factory() as db:
            assert seed(db) == 1472
            assert seed(db) == 0
            assert db.query(ChargeLine).count() == 1472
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


def test_register_renewal_and_resolve_flags():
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


def test_import_is_idempotent_and_keeps_currencies_separate():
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
        assert client.get("/costs/summary?currency=USD").json()["month_to_date"] == 10.5
        assert client.get("/costs/summary?currency=EUR").json()["month_to_date"] == 20.0
        assert client.get("/resources").json()[0]["owner"] is None
        changed = {**payload, "records": [{**payload["records"][0], "amount": "11.50"}]}
        correction = client.post("/imports", json=changed)
        assert correction.json()["records_updated"] == 1
        assert client.get("/costs/summary?currency=USD").json()["month_to_date"] == 11.5
    finally:
        app.dependency_overrides.clear()


def test_fixed_charge_occurs_once_on_billing_date():
    client, factory = client_with_db()
    try:
        with factory() as db:
            seed(db)
        before = client.get("/costs/summary?as_of=2026-11-17").json()
        after = client.get("/costs/summary?as_of=2026-11-18").json()
        assert after["month_to_date"] - before["month_to_date"] > 80
        forecast = client.get("/forecasts?as_of=2026-11-18").json()
        assert forecast["known_future_fixed"] == 0
    finally:
        app.dependency_overrides.clear()

