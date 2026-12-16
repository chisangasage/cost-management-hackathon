import json
from decimal import Decimal
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from backend import auth, integration_settings, integrations, operational, predictive_scans
from backend.connectors import software
from backend.directory import record_run
from backend.main import app
from backend.models import ChargeLine, OperationState
from backend.schemas import ChargeInput
from test_system import client_with_db


@pytest.fixture
def connected_workspace(monkeypatch, workspace_user, tmp_path):
    client, factory = client_with_db()
    monkeypatch.setenv("ZIG_INTEGRATIONS_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(operational, "engine", factory.kw["bind"])
    for module in (operational, integration_settings, software):
        monkeypatch.setattr(module, "SessionLocal", factory)
    monkeypatch.setattr(integrations, "store", predictive_scans.ScanStore(tmp_path / "scans.db"))
    for field in ("MSAI_AZURE_TENANT_ID", "MSAI_AZURE_CLIENT_ID"):
        monkeypatch.setenv(field, str(uuid4()))
    monkeypatch.setenv("MSAI_AZURE_CLIENT_SECRET", "fixture-credential")
    return client, factory


def test_existing_microsoft_sync_appears_without_a_worker_snapshot(connected_workspace):
    client, factory = connected_workspace
    with factory() as db:
        record_run(db, "m365", detail={"plans": 18, "people": 179, "warnings": []})
    result = client.get("/integrations").raise_for_status().json()
    microsoft = next(row for row in result["sources"] if row["id"] == "microsoft365")
    assert (microsoft["status"], microsoft["evidence"]["plans"]) == ("current", 18)
    assert microsoft["succeeded_at"]


def test_saved_connection_is_redacted_and_used_by_the_sync(connected_workspace, monkeypatch):
    client, factory = connected_workspace
    secret = "fixture-admin-credential"
    endpoint = "/integrations/connections/openai"
    response = client.put(endpoint, json={"admin_key": secret}).raise_for_status()
    assert secret not in response.text and response.json()["status"] == "ready_to_sync"
    with factory() as db:
        stored = db.get(OperationState, "integration:openai").payload
        assert secret not in json.dumps(stored)

    def fetch(_client, start, end):
        config, _ = integration_settings.configuration("openai")
        assert config["admin_key"] == secret
        return {"through": start.isoformat()}, [ChargeInput(provider="OpenAI", usage_date=start, amount=Decimal("4"),
                                                            currency="USD", source_key="live-sync-fixture")], {}

    monkeypatch.setattr(software, "_openai", fetch)
    assert client.post(endpoint + "/sync").raise_for_status().json()["status"] == "current"
    with factory() as db:
        assert db.scalar(select(ChargeLine.amount).where(ChargeLine.source_key == "live-sync-fixture")) == Decimal("4")
    viewer = auth.Principal("viewer", "Viewer", None, None, frozenset({"workspace"}))
    monkeypatch.setitem(app.dependency_overrides, auth.current_user, lambda: viewer)
    assert client.put(endpoint, json={"admin_key": "must-not-save"}).status_code == 403
    assert client.post(endpoint + "/sync").status_code == 403
    assert secret not in client.get("/integrations").text


def test_teams_requires_a_delivery_receipt_and_explicit_enable(connected_workspace, monkeypatch):
    client, _ = connected_workspace
    endpoint = "/integrations/connections/teams"
    recipient = "finance@example.com"
    workflow = "https://example.logic.azure.com/workflows/test"
    assert client.put(endpoint, json={"workflow_url": "https://unapproved.test", "finance_recipient": recipient}).status_code == 422
    assert client.put(endpoint, json={"workflow_url": workflow + "?sig=legacy", "finance_recipient": recipient}).status_code == 422
    assert client.put(endpoint, json={"workflow_url": workflow, "finance_recipient": recipient}).raise_for_status().json()["enabled"] is False
    assert client.put(endpoint + "/delivery", json={"enabled": True}).status_code == 409

    outcomes = iter(["accepted", "delivered"])

    def send(_today, *, destination_override, workflow_override):
        assert destination_override == recipient and workflow_override == workflow
        return {"status": next(outcomes)}

    monkeypatch.setattr(integrations, "deliver_renewals", send)
    assert client.post(endpoint + "/test").raise_for_status().json()["status"] == "accepted"
    assert client.put(endpoint + "/delivery", json={"enabled": True}).status_code == 409
    delivered = client.post(endpoint + "/test").raise_for_status().json()
    assert delivered["status"] == "delivered" and not delivered["connection"]["enabled"]
    assert client.put(endpoint + "/delivery", json={"enabled": True}).raise_for_status().json()["enabled"]
