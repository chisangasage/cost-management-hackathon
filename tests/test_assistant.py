import json
from datetime import date

import httpx
import pytest

from backend import assistant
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
