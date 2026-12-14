"""Persist on-demand and 24-hour scheduled forecast scans outside the billing database."""

import asyncio
import json
import logging
import os
import sqlite3
import time
from contextlib import asynccontextmanager, closing, contextmanager, suppress
from datetime import date
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel

from backend.automatic_deployment_estimates import AutomaticEstimateError, automatic_deployment_quote
from backend.database import DATA_MODE
from backend.deployment_estimates import MeterEstimateInput, estimate_meter_costs
from forecasting.accuracy import report_path
from forecasting.azure_billing import BACKFILL_REPORT_PATH
from forecasting.azure_tenant import ScanError
from forecasting.deployment_evaluation import comparison_summary, freeze_estimate, update_deployment_evidence
from forecasting.tenant_scan import run_scan
from forecasting.warning_review import update_warning_review

EVERY_SIX_HOURS = 6 * 60 * 60
ONE_DAY = 24 * 60 * 60
SCAN_LEASE = 60 * 60
logger = logging.getLogger(__name__)


class ScanRequest(BaseModel):
    period: Literal[7, 30] = 30


class WarningReviewRequest(BaseModel):
    decision: Literal["reviewed", "pending"]


class ScanStore:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def state(self, *, update: bool = False):
        if not update and not self.path.exists():
            yield {}
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=8)) as connection, connection:
            connection.execute("CREATE TABLE IF NOT EXISTS scan_state (id INTEGER PRIMARY KEY, payload TEXT NOT NULL)")
            if update:
                connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT payload FROM scan_state WHERE id = 1").fetchone()
            state = json.loads(row[0]) if row else {}
            yield state
            if update:
                connection.execute("INSERT OR REPLACE INTO scan_state VALUES (1, ?)",
                                   (json.dumps(state, default=date.isoformat, allow_nan=False),))


store = ScanStore(Path(__file__).resolve().parents[1] / "data" / "forecasting" / f"tenant_scans_{DATA_MODE}.sqlite3")


def _new_scan(period: int, source: str, now: float) -> dict:
    return {"id": uuid4().hex, "period": period, "source": source, "status": "queued", "requested_at": now}


def ensure_automatic_schedule(scan_store: ScanStore, now: float) -> None:
    """Keep a 24-hour scan window running. No start button is required."""
    with scan_store.state(update=True) as state:
        schedule = state.get("schedule")
        if schedule and schedule.get("ends_at", 0) > now:
            return
        period = (schedule or {}).get("period") or (state.get("last_scan") or {}).get("period") or 30
        if period not in (7, 30):
            period = 30
        state["schedule"] = {"period": period, "next_at": now, "ends_at": now + ONE_DAY}


def _claim(scan_store: ScanStore, now: float) -> dict | None:
    with scan_store.state(update=True) as state:
        attempt = state.get("attempt") or {}
        if attempt.get("status") == "running":
            if now - attempt["started_at"] < SCAN_LEASE:
                return None
            attempt.update(status="failed", finished_at=now, error="The previous scan was interrupted. Run it again.")
        schedule = state.get("schedule")
        if schedule and schedule["next_at"] <= now < schedule["ends_at"] and attempt.get("status") != "queued":
            elapsed_intervals = int((now - schedule["next_at"]) // EVERY_SIX_HOURS)
            schedule["next_at"] += (elapsed_intervals + 1) * EVERY_SIX_HOURS
            attempt = _new_scan(schedule["period"], "automatic", now)
        if attempt.get("status") != "queued":
            return None
        attempt.update(status="running", started_at=now)
        state["attempt"] = attempt
        return attempt


def _run_due_scan():
    ensure_automatic_schedule(store, time.time())
    attempt = _claim(store, time.time())
    if attempt is None:
        return
    result = error = None
    try:
        result = run_scan(date.today(), attempt["period"], demo=DATA_MODE == "demo")
    except ScanError as exc:
        error = str(exc)
    except Exception:
        logger.exception("Predictive scan failed")
        error = "The scan could not finish. Try again after checking the Azure connection."
    now = time.time()
    with store.state(update=True) as state:
        if (state.get("attempt") or {}).get("id") != attempt["id"]:
            return
        state["attempt"].update(status="failed" if error else "completed", finished_at=now, error=error)
        if result is not None:
            reported = result.pop("pilot_reported")
            update_warning_review(state, result, reported, result.pop("warning_verified_costs"), now, demo=DATA_MODE == "demo")
            update_deployment_evidence(state, result.pop("deployment_changes"), result.pop("pilot_actuals"),
                                       reported=reported, resource_reported=result.pop("pilot_resource_reported"),
                                       resource_settled=result.pop("pilot_resource_settled"))
            state["last_scan"] = {**result, "finished_at": now, "source": attempt["source"]}


async def _scheduler():
    while True:
        try:
            await asyncio.to_thread(_run_due_scan)
        except sqlite3.Error:
            logger.exception("Could not update the predictive scan store")
        await asyncio.sleep(3)


@asynccontextmanager
async def _lifespan(_app):
    worker = asyncio.create_task(_scheduler())
    try:
        yield
    finally:
        worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker


router = APIRouter(prefix="/intelligence/tenant-scans", tags=["predictive analytics"], lifespan=_lifespan)


@router.get("/accuracy")
def forecast_accuracy():
    try:
        report = json.loads(report_path(DATA_MODE).read_text(encoding="utf-8"))
        if not isinstance(report, dict) or report.get("mode") != DATA_MODE:
            raise ValueError("Forecast accuracy report mode does not match the dashboard")
    except FileNotFoundError:
        return {"report": None}
    except (OSError, ValueError) as exc:
        logger.exception("Could not read the forecast accuracy report")
        raise HTTPException(503, "The saved accuracy report is unavailable. Rerun the backtest.") from exc
    if DATA_MODE == "live" and BACKFILL_REPORT_PATH.is_file():
        try:
            history = json.loads(BACKFILL_REPORT_PATH.read_text(encoding="utf-8"))
            if isinstance(history, dict) and isinstance(history.get("subscriptions"), list):
                report["billing_history"] = history
        except (OSError, ValueError):
            logger.warning("Could not read the latest Azure backfill report")
    return {"report": report}


@router.get("")
def scan_status():
    ensure_automatic_schedule(store, time.time())
    with store.state() as state:
        schedule = state.get("schedule")
        if schedule and schedule["ends_at"] <= time.time():
            schedule = None
        deployments = sorted(state.get("deployments", {}).values(), key=lambda row: row["changed_at"], reverse=True)
        warnings = sorted(state.get("budget_warning_review", {}).values(), key=lambda row: row["first_seen"], reverse=True)
        webhook = urlsplit(os.getenv("TEAMS_WEBHOOK_URL", "")) if DATA_MODE == "live" else None
        return {"attempt": state.get("attempt"), "last_scan": state.get("last_scan"), "schedule": schedule,
                "deployments": deployments, "deployment_summary": comparison_summary(deployments), "budget_warnings": warnings,
                "teams_configured": bool(webhook and webhook.scheme == "https" and webhook.hostname and webhook.path)}


@router.put("/budget-warnings/{warning_id}/review")
def review_budget_warning(warning_id: str, request: WarningReviewRequest):
    with store.state(update=True) as state:
        row = state.get("budget_warning_review", {}).get(warning_id)
        if row is None:
            raise HTTPException(404, "This budget warning is missing from the review queue.")
        row["reviewed_at"] = (row["reviewed_at"] or time.time()) if request.decision == "reviewed" else None
        return row


@router.post("/deployments/{change_id}/estimate", status_code=201)
def save_deployment_estimate(change_id: str, inputs: MeterEstimateInput):
    if inputs.budget_id or not inputs.additional_to_forecast:
        raise HTTPException(422, "Confirm that the meter quantities cover only the added usage for this deployment.")
    deployment = _deployment_before_estimate(change_id)
    today = date.today()
    quote = estimate_meter_costs(inputs, today, _deployment_budget(deployment, today), demo=DATA_MODE == "demo")
    return _save_deployment_forecast(change_id, freeze_estimate(deployment, quote, today))


@router.post("/deployments/{change_id}/auto-estimate", status_code=201)
def estimate_detected_deployment(change_id: str):
    deployment = _deployment_before_estimate(change_id)
    today = date.today()
    added = deployment["change_type"] == "Create"
    try:
        quote = automatic_deployment_quote(deployment, today, _deployment_budget(deployment, today, allow_baseline=added),
                                           demo=DATA_MODE == "demo")
    except AutomaticEstimateError as exc:
        raise HTTPException(422, str(exc)) from exc
    context = deployment if added else {**deployment, "baseline": None}
    estimate = {**freeze_estimate(context, quote, today), "automatic": True, "additional": added}
    return _save_deployment_forecast(change_id, estimate)


def _deployment_before_estimate(change_id: str) -> dict:
    with store.state() as state:
        deployment = (state.get("deployments") or {}).get(change_id)
    if deployment is None:
        raise HTTPException(404, "This Azure deployment is missing from the scan. Refresh the watchlist.")
    if deployment.get("estimate"):
        raise HTTPException(409, "A forecast for this deployment is already saved.")
    return deployment


def _deployment_budget(deployment: dict, today: date, *, allow_baseline: bool = True) -> dict | None:
    baseline = deployment.get("baseline") or {}
    if baseline.get("as_of") != today.isoformat() or not baseline.get("budget"):
        return None
    group_projection = baseline.get("month_end") if allow_baseline else None
    return {"projected_spend": group_projection or 0, "budget": baseline["budget"],
            "model": baseline["model"], "budget_source": baseline.get("budget_source"),
            "deployment_only": group_projection is None}


def _save_deployment_forecast(change_id: str, estimate: dict) -> dict:
    estimate = jsonable_encoder(estimate)
    with store.state(update=True) as state:
        latest = state["deployments"][change_id]
        if latest.get("estimate"):
            raise HTTPException(409, "A forecast for this deployment is already saved.")
        latest["estimate"] = estimate
    return estimate


@router.post("", status_code=202)
def request_scan(request: ScanRequest):
    now = time.time()
    with store.state(update=True) as state:
        attempt = state.get("attempt") or {}
        if attempt.get("status") == "queued" or (attempt.get("status") == "running" and now - attempt["started_at"] < SCAN_LEASE):
            raise HTTPException(409, "A predictive scan is already in progress.")
        state["attempt"] = _new_scan(request.period, "manual", now)
    return {"status": "queued"}


@router.put("/schedule")
def enable_schedule(request: ScanRequest):
    now = time.time()
    with store.state(update=True) as state:
        state["schedule"] = {"period": request.period, "next_at": now, "ends_at": now + ONE_DAY}
    return scan_status()


@router.delete("/schedule")
def stop_schedule():
    with store.state(update=True) as state:
        state.pop("schedule", None)
    return scan_status()
