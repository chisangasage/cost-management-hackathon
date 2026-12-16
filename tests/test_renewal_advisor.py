import json

import httpx

from backend import renewal_advisor
from test_system import client_with_db


def base(**overrides):
    facts = {"name": "Visio Plan 2", "vendor": "Microsoft 365", "status": "active", "owner": "Ops", "seats_bought": 6,
             "seats_assigned": 1, "unassigned_seats": 5, "seats_held_by_disabled_accounts": 0, "monthly_cost": 90.0,
             "price_per_seat_per_month": 15.0, "currency": "USD", "microsoft_licence_state": "Enabled",
             "renewal_date": "2026-12-23", "days_to_renewal": 8, "renewal_status": "due", "decision_so_far": None}
    return {**facts, **overrides}


def test_rules_cover_reduce_cancel_review_and_keep():
    assert renewal_advisor.rules(base())["action"] == "reduce"
    assert renewal_advisor.rules(base())["seats_to_keep"] == 1
    assert renewal_advisor.rules(base(seats_assigned=2, seats_held_by_disabled_accounts=2))["action"] == "cancel"
    assert renewal_advisor.rules(base(microsoft_licence_state="Suspended", seats_assigned=30))["action"] == "review"
    assert renewal_advisor.rules(base(seats_assigned=6, unassigned_seats=0))["action"] == "keep"


def test_without_ai_the_rules_answer_and_savings_are_computed(monkeypatch):
    monkeypatch.delenv("AZURE_OPENAI_API_KEY", raising=False)
    advice = renewal_advisor.build_advice(base())
    assert advice["source"] == "rules" and advice["monthly_saving"] == 75.0 and advice["annual_saving"] == 900.0


def test_model_picks_the_action_but_python_computes_the_money(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "test")
    monkeypatch.setenv("AZURE_OPENAI_CHAT_DEPLOYMENT", "gpt")
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://zig.openai.azure.com")
    answer = {"action": "reduce", "seats_to_keep": 99, "reasons": ["Only one person uses it.", "It saves $1,000,000."], "confidence": "high"}

    def fake_post(url, **kwargs):
        assert kwargs["json"]["text"]["format"]["type"] == "json_schema"
        body = {"output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(answer)}]}]}
        return httpx.Response(200, json=body, request=httpx.Request("POST", url))

    monkeypatch.setattr(renewal_advisor.httpx, "post", fake_post)
    advice = renewal_advisor.build_advice(base())
    # seats_to_keep is clamped to what was bought, so the invented saving can't appear in the numbers.
    assert advice["source"] == "ai" and advice["seats_to_keep"] == 6 and advice["monthly_saving"] == 0


def test_advice_endpoint_stores_history_and_lists_latest(monkeypatch, workspace_user):
    monkeypatch.setenv("ZIG_ALLOW_LIVE_SUBSCRIPTION_WRITES", "1")
    monkeypatch.delenv("AZURE_OPENAI_API_KEY", raising=False)
    client, _ = client_with_db()
    row = client.post("/subscriptions", json={
        "provider": "Fireflies", "name": "Business", "owner": "Ops", "category": "Meetings", "status": "active",
        "recurring_amount": "10", "pricing_basis": "per_seat", "seats": 10, "start_date": "2026-11-01"}).json()
    advice = client.post(f"/renewals/{row['id']}/advice")
    assert advice.status_code == 200 and advice.json()["action"] in renewal_advisor.ACTIONS
    assert str(row["id"]) in client.get("/renewals/advice").json()
    assert "advice" in [item["kind"] for item in client.get(f"/subscriptions/{row['id']}/history").json()]
