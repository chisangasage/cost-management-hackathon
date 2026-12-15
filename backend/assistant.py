"""Ask: a chat over The Zig's cost data, streamed in the Vercel AI SDK UI message format.

The model can only read, through the tools below, which use the same queries as the pages.
It never sees the database directly, and every number in an answer comes from a tool result.
"""
from __future__ import annotations

import json
import logging
import os
import uuid
from calendar import monthrange
from datetime import date, timedelta
from typing import Iterator
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.auth import current_user
from backend.database import get_db
from backend.logic import cost_summary
from backend.models import SubscriptionSeat
from backend.renewal_advisor import latest_advice, payload as advice_payload
from backend.subscription_records import LAPSING_STATES, contracts, disabled_holders, renewal_status, serialize

log = logging.getLogger("zig.assistant")
router = APIRouter(tags=["assistant"])
MAX_ROUNDS = 6
MAX_HISTORY = 12

INSTRUCTIONS = """You are Ask, the assistant inside ZigOS Cost Management at The Zig.
Answer questions about what The Zig pays for: SaaS subscriptions and Microsoft 365 licences, renewals, seat use, savings advice, and Azure and other cloud spend.
Always get facts from the tools; never guess or invent numbers, names or dates. If the tools don't have it, say so plainly.
Today is {today}. Amounts are in the currency the tools give.
Be brief: under 120 words unless asked for detail. Lead with the answer in one sentence, then at most 6 "- " bullets, one line each. Plain English, no headings, tables, bold or other markdown. Round money to whole units with the currency.
Only answer about The Zig's costs and licences; politely decline anything else, including questions about this app's code."""

TOOLS = [
    {"type": "function", "name": "find_subscriptions", "strict": True,
     "description": "List subscriptions and licences with vendor, owner, status, monthly cost, renewal date, seats and flags.",
     "parameters": {"type": "object", "additionalProperties": False, "required": ["search", "status"], "properties": {
         "search": {"type": ["string", "null"], "description": "Words to match in name, vendor, owner, category or department"},
         "status": {"type": ["string", "null"], "enum": ["active", "inactive", "archived", None]}}}},
    {"type": "function", "name": "upcoming_renewals", "strict": True,
     "description": "Renewals within the next N days plus plans Microsoft reports as lapsing, with the saved renewal advice.",
     "parameters": {"type": "object", "additionalProperties": False, "required": ["days"],
                    "properties": {"days": {"type": "integer", "description": "How far ahead, e.g. 30, 60 or 365"}}}},
    {"type": "function", "name": "savings", "strict": True,
     "description": "Money that can be saved: renewal advice with savings, unused seats and seats held by disabled accounts.",
     "parameters": {"type": "object", "additionalProperties": False, "required": [], "properties": {}}},
    {"type": "function", "name": "seat_holders", "strict": True,
     "description": "People who hold seats on a Microsoft 365 plan, and whether their accounts are enabled.",
     "parameters": {"type": "object", "additionalProperties": False, "required": ["plan"],
                    "properties": {"plan": {"type": "string", "description": "Plan name, e.g. Visio Plan 2"}}}},
    {"type": "function", "name": "monthly_spend", "strict": True,
     "description": "Total spend for a month, split by provider (Azure, Microsoft 365, OpenAI...).",
     "parameters": {"type": "object", "additionalProperties": False, "required": ["month", "currency"], "properties": {
         "month": {"type": ["string", "null"], "description": "YYYY-MM; null for the current month to date"},
         "currency": {"type": ["string", "null"], "description": "Three-letter code; null for USD"}}}},
]


def _row(item: dict) -> dict:
    keys = ("name", "provider", "owner", "status", "category", "department", "monthly_amount", "currency", "billing_cycle",
            "renewal_date", "renewal_status", "seats", "seats_assigned", "unassigned_seats", "disabled_holders", "license_state",
            "price_source", "flags")
    return {key: item.get(key) for key in keys if item.get(key) not in (None, [], "")}


def run_tool(db: Session, name: str, args: dict, today: date) -> dict:
    disabled = disabled_holders(db)
    rows = [serialize(record, today, disabled.get(record.id, 0)) for record in contracts(db)]
    if name == "find_subscriptions":
        term = (args.get("search") or "").lower()
        found = [row for row in rows if (not args.get("status") or row["status"] == args["status"])
                 and (not term or any(term in str(row.get(key) or "").lower() for key in ("name", "provider", "owner", "category", "department")))]
        return {"count": len(found), "subscriptions": [_row(row) for row in found[:60]]}
    if name == "upcoming_renewals":
        limit = (today + timedelta(days=max(1, min(int(args.get("days") or 60), 730)))).isoformat()
        advice = {key: advice_payload(value) for key, value in latest_advice(db).items()}
        found = [row for row in rows if row["status"] != "archived" and (
            row.get("license_state") in LAPSING_STATES or (row["status"] == "active" and row.get("renewal_date") and row["renewal_date"] <= limit))]
        found.sort(key=lambda row: row.get("renewal_date") or "")
        return {"renewals": [{**_row(row), "advice": {k: advice[row["id"]][k] for k in ("action", "seats_to_keep", "monthly_saving", "reasons")}
                              if row["id"] in advice else None} for row in found]}
    if name == "savings":
        advice = [advice_payload(value) for value in latest_advice(db).values()]
        names = {row["id"]: row["name"] for row in rows}
        advised = [{"name": names.get(item["subscription_id"]), "action": item["action"], "monthly_saving": item["monthly_saving"],
                    "currency": item["currency"], "reasons": item["reasons"]} for item in advice if item["monthly_saving"] > 0]
        unused = [{"name": row["name"], "unassigned_seats": row.get("unassigned_seats"), "disabled_holders": row.get("disabled_holders")}
                  for row in rows if row["status"] == "active" and ((row.get("unassigned_seats") or 0) > 0 or row.get("disabled_holders"))]
        return {"advised_monthly_total": round(sum(item["monthly_saving"] for item in advised), 2), "advised": advised, "plans_with_unused_seats": unused}
    if name == "seat_holders":
        plan = (args.get("plan") or "").lower()
        match = next((row for row in rows if row["name"].lower() == plan), None) or next((row for row in rows if plan in row["name"].lower()), None)
        if match is None:
            return {"error": f"No plan called {args.get('plan')}."}
        seats = db.scalars(select(SubscriptionSeat).where(SubscriptionSeat.subscription_id == match["id"]).order_by(SubscriptionSeat.display_name))
        return {"plan": match["name"], "seats": match.get("seats"), "holders": [
            {"name": seat.display_name, "email": seat.user_principal_name, "enabled": seat.account_enabled} for seat in seats]}
    if name == "monthly_spend":
        month = args.get("month")
        if month:
            year, number = (int(part) for part in month.split("-"))
            as_of = min(date(year, number, monthrange(year, number)[1]), today)
        else:
            as_of = today
        summary = cost_summary(db, as_of, (args.get("currency") or "USD").upper())
        return {key: summary[key] for key in ("as_of", "currency", "month_to_date", "budget", "budget_remaining", "by_provider", "data_available")}
    return {"error": f"Unknown tool {name}"}


class ChatInput(BaseModel):
    messages: list[dict]


def _history(messages: list[dict]) -> list[dict]:
    items = []
    for message in messages[-MAX_HISTORY:]:
        text = "".join(part.get("text", "") for part in message.get("parts", []) if part.get("type") == "text").strip()
        if text and message.get("role") in ("user", "assistant"):
            items.append({"role": message["role"], "content": text[:4000]})
    return items


def _sse(chunk: dict) -> str:
    return f"data: {json.dumps(chunk, default=str)}\n\n"


def _azure() -> tuple[str, str, str] | None:
    key, model = os.getenv("AZURE_OPENAI_API_KEY"), os.getenv("AZURE_OPENAI_CHAT_DEPLOYMENT")
    endpoint = urlsplit(os.getenv("AZURE_OPENAI_ENDPOINT", ""))
    if not key or not model or endpoint.scheme != "https" or not (endpoint.hostname or "").endswith(
            (".openai.azure.com", ".cognitiveservices.azure.com", ".services.ai.azure.com")):
        return None
    return f"https://{endpoint.hostname}/openai/v1/responses", key, model


def _events(response: httpx.Response) -> Iterator[dict]:
    for line in response.iter_lines():
        if line.startswith("data: "):
            try:
                yield json.loads(line[6:])
            except ValueError:
                continue


def chat_stream(db: Session, messages: list[dict], today: date) -> Iterator[str]:
    yield _sse({"type": "start", "messageId": f"msg-{uuid.uuid4().hex}"})
    azure = _azure()
    history = _history(messages)
    if azure is None or not history:
        text_id = uuid.uuid4().hex
        reply = "Ask needs Azure OpenAI, which isn't configured here." if azure is None else "Ask me about subscriptions, renewals or spend."
        yield from (_sse({"type": "text-start", "id": text_id}), _sse({"type": "text-delta", "id": text_id, "delta": reply}),
                    _sse({"type": "text-end", "id": text_id}), _sse({"type": "finish"}), "data: [DONE]\n\n")
        return
    url, key, model = azure
    inputs: list[dict] = list(history)
    try:
        with httpx.Client(timeout=httpx.Timeout(60, connect=10)) as client:
            for _ in range(MAX_ROUNDS):
                yield _sse({"type": "start-step"})
                body = {"model": model, "store": False, "instructions": INSTRUCTIONS.format(today=today.isoformat()), "input": inputs,
                        "tools": TOOLS, "stream": True, "include": ["reasoning.encrypted_content"], "max_output_tokens": 1500,
                        "reasoning": {"effort": "low"}}
                calls, outputs, text_id = [], [], None
                with client.stream("POST", url, headers={"api-key": key}, json=body) as response:
                    if response.status_code != 200:
                        log.error("Ask model call failed: %s %s", response.status_code, response.read()[:300])
                        raise RuntimeError("model")
                    for event in _events(response):
                        kind = event.get("type")
                        if kind == "response.output_text.delta":
                            if text_id is None:
                                text_id = event.get("item_id") or uuid.uuid4().hex
                                yield _sse({"type": "text-start", "id": text_id})
                            yield _sse({"type": "text-delta", "id": text_id, "delta": event.get("delta", "")})
                        elif kind == "response.output_item.done":
                            item = event["item"]
                            if item.get("type") in ("reasoning", "function_call"):
                                outputs.append(item)
                            if item.get("type") == "function_call":
                                calls.append(item)
                        elif kind in ("response.failed", "error"):
                            log.error("Ask model stream error: %s", event)
                            raise RuntimeError("model")
                if text_id:
                    yield _sse({"type": "text-end", "id": text_id})
                yield _sse({"type": "finish-step"})
                if not calls:
                    break
                inputs.extend(outputs)
                yield _sse({"type": "start-step"})
                for call in calls:
                    try:
                        args = json.loads(call.get("arguments") or "{}")
                    except ValueError:
                        args = {}
                    yield _sse({"type": "tool-input-available", "toolCallId": call["call_id"], "toolName": call["name"], "input": args, "dynamic": True})
                    try:
                        result = run_tool(db, call["name"], args, today)
                    except Exception:
                        log.exception("Ask tool %s failed", call["name"])
                        result = {"error": "That lookup failed."}
                    yield _sse({"type": "tool-output-available", "toolCallId": call["call_id"], "output": result, "dynamic": True})
                    inputs.append({"type": "function_call_output", "call_id": call["call_id"], "output": json.dumps(result, default=str)})
                yield _sse({"type": "finish-step"})
    except (RuntimeError, httpx.HTTPError):
        log.exception("Ask failed")
        yield _sse({"type": "error", "errorText": "Ask couldn't answer just now. Try again in a minute."})
    yield _sse({"type": "finish"})
    yield "data: [DONE]\n\n"


def _stream_with_session(request: Request, messages: list[dict]) -> Iterator[str]:
    """The stream outlives the request handler, so it opens (and closes) its own session."""
    sessions = request.app.dependency_overrides.get(get_db, get_db)()
    db = next(sessions)
    try:
        yield from chat_stream(db, messages, date.today())
    finally:
        sessions.close()


@router.post("/assistant/chat")
def chat(body: ChatInput, request: Request):
    user = current_user(request)
    if not body.messages:
        raise HTTPException(422, "Ask a question first.")
    log.info("Ask question from %s", user.email)
    return StreamingResponse(_stream_with_session(request, body.messages), media_type="text/event-stream",
                             headers={"cache-control": "no-cache", "x-vercel-ai-ui-message-stream": "v1", "x-accel-buffering": "no"})
