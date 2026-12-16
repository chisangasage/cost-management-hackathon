from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from backend.microsoft365 import apply_licenses, renewal_alerts
from backend.models import ChargeLine, Provider, Subscription, SubscriptionSeat
from backend.recurring_charges import SOURCE, billing_dates, rebuild_charges
from test_system import client_with_db

TODAY = date(2026, 12, 14)


@pytest.fixture(autouse=True)
def edit_workspace(workspace_user, monkeypatch):
    monkeypatch.setenv("ZIG_ALLOW_LIVE_SUBSCRIPTION_WRITES", "1")



def record(**values) -> Subscription:
    base = dict(name="Fireflies", status="active", billing_cycle="monthly", pricing_basis="flat",
                recurring_amount=Decimal("10"), currency="USD", reminder_days=30)
    return Subscription(**{**base, **values})


def test_monthly_billing_backfills_from_start_on_the_renewal_day():
    dates = billing_dates(record(start_date=date(2026, 9, 3), renewal_date=date(2027, 1, 31)), TODAY)
    assert dates == [date(2026, 9, 30), date(2026, 10, 31), date(2026, 11, 30)]


def test_billing_stops_at_end_date_and_annual_posts_once_a_year():
    assert billing_dates(record(start_date=date(2026, 1, 10), end_date=date(2026, 3, 9)), TODAY) == [date(2026, 1, 10), date(2026, 2, 10)]
    annual = record(billing_cycle="annual", start_date=date(2024, 5, 1), renewal_date=date(2027, 5, 1))
    assert billing_dates(annual, TODAY) == [date(2024, 5, 1), date(2025, 5, 1), date(2026, 5, 1)]
    assert billing_dates(record(start_date=None), TODAY) == []


def test_rebuild_replaces_rows_instead_of_duplicating():
    _, factory = client_with_db()
    with factory() as db:
        row = record(provider=Provider(name="Fireflies"), start_date=date(2026, 10, 1), pricing_basis="per_seat", seats=3)
        db.add(row)
        db.flush()
        assert rebuild_charges(db, row, TODAY) == 3
        row.recurring_amount = Decimal("12")
        assert rebuild_charges(db, row, TODAY) == 3
        amounts = db.scalars(select(ChargeLine.amount).where(ChargeLine.source == SOURCE)).all()
        assert amounts == [Decimal("36")] * 3


def test_registered_subscription_shows_in_overview_totals():
    client, _ = client_with_db()
    created = client.post("/subscriptions", json={
        "provider": "Anthropic", "name": "Claude Team", "owner": "Ops", "category": "AI", "status": "active",
        "recurring_amount": "150", "start_date": "2026-11-01", "renewal_date": "2027-01-01"}).json()
    summary = client.get("/costs/summary?as_of=2026-12-14").json()
    assert {"provider": "Anthropic", "amount": 150.0} in summary["by_provider"]
    assert created["start_date"] == "2026-11-01"
    client.put(f"/subscriptions/{created['id']}", json={
        "provider": "Anthropic", "name": "Claude Team", "owner": "Ops", "category": "AI", "status": "active",
        "recurring_amount": "200", "start_date": "2026-11-01", "renewal_date": "2027-01-01"})
    summary = client.get("/costs/summary?as_of=2026-12-14").json()
    assert {"provider": "Anthropic", "amount": 200.0} in summary["by_provider"]


GRAPH = {
    "skus": [
        {"skuId": "sku-bp", "skuPartNumber": "SPB", "appliesTo": "User", "capabilityStatus": "Enabled",
         "consumedUnits": 7, "prepaidUnits": {"enabled": 10, "warning": 0}},
        {"skuId": "sku-free", "skuPartNumber": "FLOW_FREE", "appliesTo": "User", "capabilityStatus": "Enabled",
         "consumedUnits": 40, "prepaidUnits": {"enabled": 10000}},
        {"skuId": "sku-odd", "skuPartNumber": "MYSTERY_SKU", "appliesTo": "User", "capabilityStatus": "Warning",
         "consumedUnits": 2, "prepaidUnits": {"enabled": 0, "warning": 2}},
    ],
    "commercial": [
        {"skuId": "sku-bp", "status": "Enabled", "nextLifecycleDateTime": "2026-12-30T00:00:00Z", "createdDateTime": "2026-10-01T00:00:00Z"},
    ],
    "holders": {"sku-bp": [
        {"id": "u1", "displayName": "Ada", "userPrincipalName": "ada@example.com", "accountEnabled": True},
        {"id": "u2", "displayName": "Leaver", "userPrincipalName": "leaver@example.com", "accountEnabled": False},
    ]},
    "warnings": [],
}


def test_graph_sync_creates_priced_plans_and_keeps_manual_prices():
    client, factory = client_with_db()
    with factory() as db:
        assert apply_licenses(db, GRAPH, TODAY)["plans"] == 2
        premium = db.scalar(select(Subscription).where(Subscription.external_ref == "sku-bp"))
        assert (premium.name, premium.recurring_amount, premium.price_source) == ("Microsoft 365 Business Premium", Decimal("22.00"), "list")
        assert (premium.seats, premium.seats_assigned, premium.renewal_date) == (10, 7, date(2026, 12, 30))
        assert db.query(SubscriptionSeat).count() == 2
        assert db.scalar(select(Subscription).where(Subscription.external_ref == "sku-odd")).price_source == "none"
        premium.recurring_amount, premium.price_source = Decimal("19.80"), "manual"
        db.commit()
        apply_licenses(db, GRAPH, TODAY)
        assert db.scalar(select(Subscription).where(Subscription.external_ref == "sku-bp")).recurring_amount == Decimal("19.80")
        alerts = {item["id"].split("-")[0] for item in renewal_alerts(db, TODAY)}
        assert alerts == {"renewal", "seats", "license"}
    rows = {row["name"]: row for row in client.get("/subscriptions").json()}
    flags = rows["Microsoft 365 Business Premium"]["flags"]
    assert "3 unassigned seats" in flags and "1 seat held by disabled accounts" in flags
    assert "Microsoft reports this plan as Warning" in rows["MYSTERY SKU"]["flags"]


def test_plan_removed_from_tenant_is_cancelled():
    _, factory = client_with_db()
    with factory() as db:
        apply_licenses(db, GRAPH, TODAY)
        apply_licenses(db, {**GRAPH, "skus": GRAPH["skus"][1:]}, TODAY)
        assert db.scalar(select(Subscription).where(Subscription.external_ref == "sku-bp")).status == "cancelled"


def test_ignored_plan_still_in_tenant_is_archived_not_deleted():
    _, factory = client_with_db()
    with factory() as db:
        apply_licenses(db, GRAPH, TODAY)
        renamed = [{**sku, "skuPartNumber": "PHONESYSTEM_VIRTUALUSER"} if sku["skuId"] == "sku-bp" else sku for sku in GRAPH["skus"]]
        apply_licenses(db, {**GRAPH, "skus": renamed}, TODAY)
        row = db.scalar(select(Subscription).where(Subscription.external_ref == "sku-bp"))
        assert (row.status, row.license_state) == ("archived", "Enabled")


def test_patch_applies_one_action_and_logs_it():
    client, _ = client_with_db()
    created = client.post("/subscriptions", json={
        "provider": "Fireflies", "name": "Pro", "owner": "Ops", "category": "Meetings", "status": "active",
        "recurring_amount": "10", "start_date": "2026-11-01"}).json()
    row = client.patch(f"/subscriptions/{created['id']}", json={"owner": None}).json()
    assert row["owner"] is None and "Missing owner" in row["flags"]
    row = client.patch(f"/subscriptions/{created['id']}", json={"status": "inactive"}).json()
    assert row["status"] == "inactive" and row["name"] == "Pro"
    assert client.patch(f"/subscriptions/{created['id']}", json={"end_date": "2026-01-01"}).status_code == 422
    kinds = [item["kind"] for item in client.get(f"/subscriptions/{created['id']}/history").json()]
    assert kinds.count("updated") == 2


def test_status_set_by_hand_survives_sync_until_microsoft_state_changes():
    _, factory = client_with_db()
    with factory() as db:
        apply_licenses(db, GRAPH, TODAY)
        row = db.scalar(select(Subscription).where(Subscription.external_ref == "sku-bp"))
        row.status = "inactive"
        db.commit()
        apply_licenses(db, GRAPH, TODAY)
        assert row.status == "inactive"
        suspended = {**GRAPH, "skus": [{**GRAPH["skus"][0], "capabilityStatus": "Suspended"}, *GRAPH["skus"][1:]]}
        apply_licenses(db, suspended, TODAY)
        assert row.status == "inactive" and row.license_state == "Suspended"



def test_owner_only_session_cannot_access_tenant_features(monkeypatch):
    from backend.auth import Principal, current_user
    from backend.main import app

    client, _ = client_with_db()
    subject = "93da2f7f-3603-40b7-a2ba-77b794a177d0"
    row = client.post("/subscriptions", json={
        "provider": "Fireflies", "name": "Pro", "owner": "Ops", "owner_subject": subject,
        "category": "Meetings", "status": "active", "recurring_amount": "10",
    }).json()
    owner = Principal("test-owner", "Test Owner", None, subject, frozenset({"owned"}))
    monkeypatch.setitem(app.dependency_overrides, current_user, lambda: owner)
    record_id = row["id"]

    assert client.get("/directory/users").status_code == 403
    assert client.get("/m365/status").status_code == 403
    assert client.post("/m365/sync").status_code == 403
    assert client.post("/assistant/chat", json={"messages": [{"role": "user"}]}).status_code == 403
    assert client.patch(f"/subscriptions/{record_id}", json={"recurring_amount": 1}).status_code == 403
    assert client.patch(f"/subscriptions/{record_id}", json={"reminder_days": 14}).json()["reminder_days"] == 14
