from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.database import Base
from backend.intelligence import allocation, client_onboarding_scenario, credit_runway, resource_group_budgets, resource_usage_forecast, spend_horizons
from backend.models import ChargeLine, CreditPool, Provider, Resource, ScopedBudget, Subscription, UsageDaily
from backend.ingest import import_records
from backend.schemas import ImportInput, ChargeInput
from backend.daily_job import send_teams_alerts


def memory_db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    return Session(engine)


def test_mcpp_budget_scope_and_fallback_are_explicit(monkeypatch):
    sid = "10000000-0000-4000-8000-000000000010"
    monkeypatch.setenv("ZIG_AZURE_SUBSCRIPTION_ID", sid)
    with memory_db() as db:
        provider = Provider(name="Azure")
        db.add(provider)
        db.flush()
        account = Subscription(provider_id=provider.id, name="MCPP", external_account_id=sid, currency="USD", synthetic=False)
        db.add(account)
        db.flush()
        for group in ("Budgeted", "Fallback"):
            resource = Resource(provider_id=provider.id, subscription_id=account.id, external_id=f"/subscriptions/{sid}/resourceGroups/{group}/providers/Microsoft.Compute/virtualMachines/vm", name=group, kind="vm", synthetic=False)
            db.add(resource)
            db.flush()
            db.add(ChargeLine(provider_id=provider.id, subscription_id=account.id, resource_id=resource.id, usage_date=date(2026, 12, 2), source_key=group, source="test", amount=Decimal("20"), currency="USD", charge_type="usage", synthetic=False))
        db.add(ScopedBudget(provider_id=provider.id, subscription_id=account.id, scope_type="resource_group", scope_key="budgeted", external_id="test-budget", name="Azure set budget", monthly_limit=Decimal("100"), currency="USD", source="Azure"))
        db.commit()
        rows = resource_group_budgets(db, date(2026, 12, 3))["groups"]
        assert {row["resource_group"]: (row["budget"], row["budget_source"]) for row in rows} == {"budgeted": (100.0, "Azure"), "fallback": (500.0, "fallback")}
        assert allocation(db, date(2026, 12, 3), "USD", "project")["assigned_share_pct"] == 0


def test_horizons_require_history_and_credit_runway_requires_fresh_balance():
    with memory_db() as db:
        provider = Provider(name="OpenAI")
        db.add(provider)
        db.flush()
        for index in range(32):
            day = date(2026, 11, 1) + timedelta(days=index)
            db.add(ChargeLine(provider_id=provider.id, usage_date=day, source_key=f"day-{index}", source="test", amount=Decimal("10"), currency="USD", charge_type="usage", synthetic=False))
        pool = CreditPool(provider_id=provider.id, name="API credits", remaining=Decimal("50"), unit="USD", balance_as_of=date(2026, 12, 3), source="invoice")
        db.add(pool)
        db.commit()
        horizons = spend_horizons(db, date(2026, 12, 3), "USD", "OpenAI")["horizons"]
        assert [row["available"] for row in horizons] == [True, True, False, False]
        runway = credit_runway(db, date(2026, 12, 3))[0]
        assert runway["status"] == "within_7_days"
        assert runway["exhaustion_date"] == "2026-12-08"
        assert credit_runway(db, date(2026, 12, 7))[0]["status"] == "balance_stale"


def test_high_precision_charge_reimport_is_stable():
    with memory_db() as db:
        charge = ChargeInput(provider="Azure", source_key="precise", usage_date=date(2026, 12, 1), amount=Decimal("1.123456789123"), currency="USD")
        payload = ImportInput(source="azure-test", records=[charge])
        assert import_records(db, payload)["records_inserted"] == 1
        assert import_records(db, payload)["unchanged"] == 1


def test_usage_forecast_gates_long_horizons_and_scenario_states_assumptions():
    with memory_db() as db:
        provider = Provider(name="Azure")
        db.add(provider)
        db.flush()
        resource = Resource(provider_id=provider.id, external_id="/test/resource", name="test", kind="vm", synthetic=False)
        db.add(resource)
        db.flush()
        for index in range(32):
            db.add(UsageDaily(resource_id=resource.id, usage_date=date(2026, 11, 1) + timedelta(days=index), metric="compute-hours", quantity=Decimal("8"), unit="hours"))
        db.commit()
        result = resource_usage_forecast(db, date(2026, 12, 3), resource.external_id, "compute-hours", "hours")
        assert [row["available"] for row in result["horizons"]] == [True, True, False, False]
        assert result["horizons"][1]["forecast_quantity"] == 56
    scenario = client_onboarding_scenario(date(2026, 12, 3), Decimal("5"), Decimal("100"), Decimal("20"), 1, "USD")
    assert scenario["incremental_total"] == 265
    assert scenario["method"].startswith("Input-based")


def test_teams_alert_delivery_is_deduplicated(monkeypatch):
    calls = []

    class Response:
        def raise_for_status(self):
            return None

    def fake_post(url, json, timeout):
        calls.append((url, json["text"]))
        return Response()

    monkeypatch.setattr("backend.daily_job.httpx.post", fake_post)
    item = {"id": "budget-2026-12", "severity": "warning", "title": "Budget risk", "detail": "Pilot data"}
    forecast = {"id": "forecast-overrun-2026-12-USD", "severity": "warning", "title": "Projected overrun",
                "detail": "Forecast only message", "review_only": True}
    with memory_db() as db:
        first = send_teams_alerts(db, [item, forecast], "https://example.logic.azure.com/workflow", "Alerts Prod")
        second = send_teams_alerts(db, [item], "https://example.logic.azure.com/workflow", "Alerts Prod")
        retry = send_teams_alerts(db, [item], "https://example.logic.azure.com/workflow", "Alerts Prod", retry_accepted=True)
        assert first == {"accepted_alerts": 1, "already_accepted": 0, "webhook_requests": 1}
        assert second == {"accepted_alerts": 0, "already_accepted": 1, "webhook_requests": 0}
        assert retry == {"accepted_alerts": 1, "already_accepted": 0, "webhook_requests": 1}
        assert len(calls) == 2
        assert all("Forecast only message" not in message for _, message in calls)


def test_authenticated_workflow_uses_flow_token_and_valid_api_version(monkeypatch):
    from backend.daily_job import workflow_request
    from types import SimpleNamespace
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        return SimpleNamespace(returncode=0, stdout='{"accessToken":"test-token"}')

    def fake_post(url, **kwargs):
        captured.update({"url": url, **kwargs})
        return SimpleNamespace(status_code=202)

    monkeypatch.setattr("backend.daily_job.shutil.which", lambda _: "az.cmd")
    monkeypatch.setattr("backend.daily_job.subprocess.run", fake_run)
    monkeypatch.setattr("backend.daily_job.httpx.post", fake_post)
    workflow_request("https://sample.environment.api.powerplatform.com/powerautomate/automations/direct/workflows/1/triggers/manual/paths/invoke?api-version=1", "test")
    assert "https://service.flow.microsoft.com/" in captured["command"]
    assert "api-version=2024-10-01" in captured["url"]
    assert captured["headers"] == {"Authorization": "Bearer test-token"}
    assert captured["json"]["attachments"][0]["content"]["body"][0]["text"] == "test"
