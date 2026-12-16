import json
from datetime import date

import httpx
import pytest

from backend import assistant, assistant_data, predictive_scans
from test_system import client_with_db

@pytest.fixture(autouse=True)
def edit_workspace(workspace_user, monkeypatch):
    monkeypatch.setenv("ZIG_ALLOW_LIVE_SUBSCRIPTION_WRITES", "1")


QUESTION = {"messages": [{"id": "1", "role": "user", "parts": [{"type": "text", "text": "What renews soon?"}]}]}


def chunks(text):
    return [json.loads(line[6:]) for line in text.split("\n") if line.startswith("data: {")]


def sse(*events):
    return "".join(f"data: {json.dumps(event)}\n\n" for event in events)


class FakeStream:
    def __init__(self, body):
        self.status_code, self.body = 200, body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def iter_lines(self):
        return iter(self.body.split("\n"))


def test_without_azure_openai_ask_says_so(monkeypatch):
    monkeypatch.delenv("AZURE_OPENAI_API_KEY", raising=False)
    client, _ = client_with_db()
    response = client.post("/assistant/chat", json=QUESTION)
    assert response.headers["x-vercel-ai-ui-message-stream"] == "v1"
    text = "".join(chunk.get("delta", "") for chunk in chunks(response.text))
    assert "isn't configured" in text and response.text.endswith("data: [DONE]\n\n")


def test_model_calls_a_tool_then_answers(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "test")
    monkeypatch.setenv("AZURE_OPENAI_CHAT_DEPLOYMENT", "gpt")
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://zig.openai.azure.com")
    rounds = iter([
        sse({"type": "response.output_item.done", "item": {"type": "function_call", "call_id": "c1", "name": "upcoming_renewals", "arguments": "{\"days\": 30}"}}),
        sse({"type": "response.output_text.delta", "item_id": "m1", "delta": "Nothing renews "},
            {"type": "response.output_text.delta", "item_id": "m1", "delta": "in 30 days."}),
    ])
    sent = []

    def fake_stream(self, method, url, headers=None, json=None):
        sent.append(json)
        return FakeStream(next(rounds))

    monkeypatch.setattr(httpx.Client, "stream", fake_stream)
    client, _ = client_with_db()
    events = chunks(client.post("/assistant/chat", json=QUESTION).text)
    kinds = [event["type"] for event in events]
    assert "tool-input-available" in kinds and "tool-output-available" in kinds
    assert "".join(event.get("delta", "") for event in events) == "Nothing renews in 30 days."
    assert sent[1]["input"][-1]["type"] == "function_call_output"  # tool result went back to the model


def test_tools_read_the_register():
    client, factory = client_with_db()
    client.post("/subscriptions", json={"provider": "Fireflies", "name": "Business", "owner": "Ops", "category": "Meetings",
                                        "status": "active", "recurring_amount": "10", "start_date": "2026-11-01"})
    with factory() as db:
        found = assistant.run_tool(db, "find_subscriptions", {"search": "fireflies", "status": None}, date(2026, 12, 15))
        assert found["count"] == 1 and found["subscriptions"][0]["owner"] == "Ops"
        assert assistant.run_tool(db, "seat_holders", {"plan": "nope"}, date(2026, 12, 15))["error"]


def test_instructions_carry_name_time_and_scope():
    from datetime import date
    from backend.assistant import _instructions
    text = _instructions(date(2026, 12, 15), "Chisomo Singogo", {"timezone": "Africa/Blantyre", "local_time": "15/12/2026, 19:05"})
    assert "Tuesday 15 December 2026" in text and "Africa/Blantyre" in text and "first name Chisomo" in text
    assert "can only help with The Zig's costs" in text
    assert "user's name" not in _instructions(date(2026, 12, 15), None, None)


def test_forecast_risk_question_reads_the_tenant_scan(monkeypatch, tmp_path):
    today = date(2026, 12, 16)
    store = predictive_scans.ScanStore(tmp_path / "scan.db")
    monkeypatch.setattr(predictive_scans, "store", store)
    monkeypatch.setattr(assistant, "business_date", lambda: today)
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "test")
    monkeypatch.setenv("AZURE_OPENAI_CHAT_DEPLOYMENT", "gpt")
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://zig.openai.azure.com")
    with store.state(update=True) as state:
        state["last_scan"] = {"forecast_start": "2026-12-15", "forecast_end": "2027-01-13", "groups": 2,
            "rows": [
                {"resource_group": "app-dev", "status": "projected_overrun", "currency": "USD",
                 "month_end": 375, "budget": 200, "cost_data_through": "2026-12-14"},
                {"resource_group": "data-dev", "status": "billing_unavailable"},
            ]}
    args = {"view": "risk", "search": None, "offset": None, "currency": None}
    request_bodies = []

    def fake_stream(self, method, url, headers=None, json=None):
        request_bodies.append(json)
        if len(request_bodies) == 1:
            return FakeStream(sse({"type": "response.output_item.done", "item": {
                "type": "function_call", "call_id": "c1", "name": "azure_forecast", "arguments": serialize_args}}))
        return FakeStream(sse({"type": "response.output_text.delta", "item_id": "m1", "delta": "app-dev is projected over budget."}))

    serialize_args = json.dumps(args)
    monkeypatch.setattr(httpx.Client, "stream", fake_stream)
    client, _ = client_with_db()
    response = client.post("/assistant/chat", json={"messages": [
        {"role": "user", "parts": [{"type": "text", "text": "Do we have any risky forecasted items right now?"}]}]})
    assert response.status_code == 200
    assert request_bodies[0]["tool_choice"]["name"] == "azure_forecast"
    evidence = next(event["output"] for event in chunks(response.text) if event["type"] == "tool-output-available")
    assert evidence["groups"]["items"][0]["month_end"] == 375
    assert evidence["matching_group_statuses"]["billing_unavailable"] == 1
    assert evidence["current_budget_flags"] == 1
    assert evidence["source"]["href"] == "#predictive-analytics/azure"
    with store.state() as state:
        assert "schedule" not in state


def test_expired_scan_is_never_reported_as_current(monkeypatch, tmp_path, workspace_user):
    store = predictive_scans.ScanStore(tmp_path / "scan.db")
    monkeypatch.setattr(predictive_scans, "store", store)
    with store.state(update=True) as state:
        state["last_scan"] = {"forecast_start": "2026-12-03", "forecast_end": "2027-01-01", "rows": [
            {"resource_group": "old-flag", "status": "projected_overrun", "budget": 100, "month_end": 110}]}
    _, factory = client_with_db()
    with factory() as db:
        result = assistant.run_tool(db, "azure_forecast", {"view": "risk", "search": None, "offset": None, "currency": None},
                                    date(2026, 12, 16), user=workspace_user)
    assert result["status"] == "stale"
    assert result["current_budget_flags"] is None
    assert result["groups"]["items"][0]["resource_group"] == "old-flag"


def test_reported_spend_keeps_filtered_total_across_pages(monkeypatch, workspace_user):
    monkeypatch.setattr(assistant_data.workspace_spend, "azure_accounts", lambda: {"account": "Cloud"})
    rows = [{"id": str(index), "name": "database " + str(index), "detail": "group", "total": 7, "daily": {"2026-12-15": 7}}
            for index in range(16)]
    rows.append({"id": "other", "name": "storage", "detail": "group", "total": 1, "daily": {"2026-12-15": 1}})
    monkeypatch.setattr(assistant_data.workspace_spend, "summarize_spend_chart",
                        lambda *args, **kwargs: {"currency": "USD", "series": rows})
    _, factory = client_with_db()
    with factory() as db:
        result = assistant.run_tool(db, "reported_spend", {"dimension": "resource", "currency": "USD", "include_daily": True,
            "from_date": "2026-12-01", "through_date": "2026-12-15", "provider": "Azure", "subscription": "Cloud",
            "search": "database", "offset": 15}, date(2026, 12, 16), user=workspace_user)
    assert result["currency"] == "USD"
    assert result["total"] == 112
    assert result["daily"] == {"2026-12-15": 112}
    assert result["breakdown"]["count"] == 16
    assert result["breakdown"]["items"][0]["id"] == "15"
    assert result["breakdown"]["next_offset"] is None
