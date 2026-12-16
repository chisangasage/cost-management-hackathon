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

from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError

from backend.auth import require_operator
from backend.automatic_deployment_estimates import RESOURCE_TYPES, AutomaticEstimateError, automatic_deployment_quote
from backend.database import DATA_MODE, engine
from backend.operational import data_directory, state_record
from backend.operational import business_date
from backend.deployment_estimates import MeterEstimateInput, estimate_meter_costs
from backend.deployment_verification import verify_deployment
from forecasting.accuracy import report_path
from forecasting.azure_billing import BACKFILL_REPORT_PATH
from forecasting.azure_tenant import ScanError
from forecasting.deployment_evaluation import (
    comparison_summary, deployment_key, estimate_from_billing, estimates_by_resource, freeze_estimate, update_deployment_evidence,
)
from forecasting.tenant_scan import run_scan
from forecasting.warning_review import update_warning_review

EVERY_SIX_HOURS = 6 * 60 * 60
ONE_DAY = 24 * 60 * 60
SCAN_LEASE = 60 * 60
DEPLOYMENT_COST_THRESHOLD = 50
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


class SharedScanStore:
    @contextmanager
    def state(self, *, update: bool = False):
        with state_record(f"tenant-scans-{DATA_MODE}", update=update) as state:
            yield state


store = (SharedScanStore() if engine.dialect.name == "postgresql" else
         ScanStore(data_directory() / "forecasting" / f"tenant_scans_{DATA_MODE}.sqlite3"))


def _new_scan(period: int, source: str, now: float) -> dict:
    return {"id": uuid4().hex, "period": period, "source": source, "status": "queued", "requested_at": now}


def ensure_automatic_schedule(scan_store: ScanStore, now: float) -> None:
    """Keep a 24-hour scan window running. No start button is required."""
    with scan_store.state(update=True) as state:
        if state.get("schedule_paused"):
            return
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
    today = business_date()
    try:
        with store.state() as state:
            estimated = frozenset(estimates_by_resource(state.get("deployments", {}).values()))
        result = run_scan(today, attempt["period"], estimated_resources=estimated)
    except ScanError as exc:
        error = str(exc)
    except Exception:
        logger.exception("Predictive scan failed")
        error = "The scan could not finish. Try again after checking the Azure connection."
    if result is not None:
        try:
            _estimate_scan_deployments(attempt["id"], today, result["deployment_changes"], result["pilot_resource_reported"],
                                       set(result.pop("resource_billing_available")))
        except (sqlite3.Error, SQLAlchemyError):
            logger.exception("Could not save automatic deployment estimates")
    now = time.time()
    with store.state(update=True) as state:
        if (state.get("attempt") or {}).get("id") != attempt["id"]:
            return
        state["attempt"].update(status="failed" if error else "completed", finished_at=now, error=error)
        if result is not None:
            reported = result.pop("pilot_reported")
            update_warning_review(state, result, reported, result.pop("warning_verified_costs"), now)
            update_deployment_evidence(state, result.pop("deployment_changes"), result.pop("pilot_actuals"),
                                       reported=reported, resource_reported=result.pop("pilot_resource_reported"),
                                       resource_settled=result.pop("pilot_resource_settled"))
            state["last_scan"] = {**result, "finished_at": now, "source": attempt["source"]}
    if result is not None:
        from backend.risks import refresh_risks
        try:
            refresh_risks(business_date(), result, include_daily=False)
        except SQLAlchemyError:
            logger.exception("Could not publish Azure risk evidence")
        from backend.budget_warning_report import publish_scan_warnings
        try:
            publish_scan_warnings(business_date(), result)
        except (OSError, ValueError, KeyError):
            logger.exception("Could not publish the Azure budget warning report")


async def _scheduler():
    while True:
        try:
            await asyncio.to_thread(_run_due_scan)
        except (sqlite3.Error, SQLAlchemyError):
            logger.exception("Could not update the predictive scan store")
        await asyncio.sleep(3)


@asynccontextmanager
async def _lifespan(_app):
    if os.getenv("ZIG_EXTERNAL_WORKER") == "1":
        yield
        return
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
        report = json.loads(report_path().read_text(encoding="utf-8"))
        if not isinstance(report, dict) or report.get("mode") != DATA_MODE:
            raise ValueError("Forecast accuracy report mode does not match the dashboard")
    except FileNotFoundError:
        return {"report": None}
    except (OSError, ValueError) as exc:
        logger.exception("Could not read the forecast accuracy report")
        raise HTTPException(503, "The saved accuracy report is unavailable. Rerun the backtest.") from exc
    if BACKFILL_REPORT_PATH.is_file():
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
    return scan_snapshot()


def scan_snapshot():
    with store.state() as state:
        schedule = state.get("schedule")
        if schedule and schedule["ends_at"] <= time.time():
            schedule = None
        records = state.get("deployments", {}).values()
        estimates = estimates_by_resource(records)
        deployments = sorted((row for row in estimates.values() if row["estimate"]["quote"]["first_30_days"] > DEPLOYMENT_COST_THRESHOLD),
                             key=lambda row: (row["estimate"]["quote"]["first_30_days"], row.get("changed_at", "")), reverse=True)
        warnings = sorted(state.get("budget_warning_review", {}).values(), key=lambda row: row["first_seen"], reverse=True)
        webhook = urlsplit(os.getenv("TEAMS_WEBHOOK_URL", ""))
        return {"attempt": state.get("attempt"), "last_scan": state.get("last_scan"), "schedule": schedule,
                "deployments": deployments, "deployment_summary": comparison_summary(list(estimates.values())),
                "deployment_estimation": {"threshold": DEPLOYMENT_COST_THRESHOLD, "estimated": len(estimates),
                                          "pending": len({deployment_key(row) for row in records}) - len(estimates)},
                "budget_warnings": warnings,
                "teams_configured": bool(webhook and webhook.scheme == "https" and webhook.hostname and webhook.path)}


@router.put("/budget-warnings/{warning_id}/review", dependencies=[Depends(require_operator)])
def review_budget_warning(warning_id: str, request: WarningReviewRequest):
    with store.state(update=True) as state:
        row = state.get("budget_warning_review", {}).get(warning_id)
        if row is None:
            raise HTTPException(404, "This budget warning is missing from the review queue.")
        row["reviewed_at"] = (row["reviewed_at"] or time.time()) if request.decision == "reviewed" else None
        return row


@router.get("/deployments/{change_id}/verification")
def deployment_verification(change_id: str):
    with store.state() as state:
        deployment = state.get("deployments", {}).get(change_id)
    if deployment is None:
        raise HTTPException(404, "This Azure deployment is missing from the scan.")
    basis = (deployment.get("estimate") or {}).get("quote", {}).get("billing_basis")
    if not basis or not deployment.get("resource_id") or not deployment.get("subscription_id"):
        raise HTTPException(422, "This estimate does not have a saved Azure billing window to verify.")
    return verify_deployment(deployment, business_date())


@router.post("/deployments/{change_id}/estimate", status_code=201, dependencies=[Depends(require_operator)])
def save_deployment_estimate(change_id: str, inputs: MeterEstimateInput):
    if inputs.budget_id or not inputs.additional_to_forecast:
        raise HTTPException(422, "Confirm that the meter quantities cover only the added usage for this deployment.")
    with _deployment_estimate_claim(change_id) as deployment:
        today = date.today()
        quote = estimate_meter_costs(inputs, today, _deployment_budget(deployment, today))
        return _save_deployment_forecast(change_id, freeze_estimate(deployment, quote, today))


@router.post("/deployments/{change_id}/auto-estimate", status_code=201, dependencies=[Depends(require_operator)])
def estimate_detected_deployment(change_id: str):
    try:
        with _deployment_estimate_claim(change_id) as deployment:
            return _save_deployment_forecast(change_id, _catalog_estimate(deployment, date.today(), explain=True))
    except AutomaticEstimateError as exc:
        raise HTTPException(422, str(exc)) from exc


def _catalog_estimate(deployment: dict, today: date, *, explain: bool) -> dict:
    added = deployment["change_type"] == "Create"
    quote = automatic_deployment_quote(deployment, today, _deployment_budget(deployment, today, allow_baseline=added), explain=explain)
    context = deployment if added else {**deployment, "baseline": None}
    return {**freeze_estimate(context, quote, today), "automatic": True, "additional": added}


@contextmanager
def _deployment_estimate_claim(change_id: str, *, scan_id: str | None = None, catalog_retry: bool = False):
    now, token = time.time(), uuid4().hex
    with store.state(update=True) as state:
        records = state.get("deployments", {})
        deployment = records.get(change_id)
        if deployment is None:
            raise HTTPException(404, "This Azure deployment is missing from the scan. Refresh the watchlist.")
        key = deployment_key(deployment)
        jobs = state.setdefault("deployment_estimate_jobs", {})
        job = jobs.get(key, {})
        if any(row.get("estimate") and deployment_key(row) == key for row in records.values()):
            raise HTTPException(409, "A forecast for this resource is already saved.")
        if job.get("started_at", 0) + SCAN_LEASE > now or (catalog_retry and job.get("retry_after", 0) > now):
            raise HTTPException(409, "This resource is already being estimated or is waiting for prices to become available.")
        if scan_id is not None and state.get("attempt", {}).get("id") != scan_id:
            raise HTTPException(409, "A newer scan has started.")
        jobs[key] = {"token": token, "started_at": now}
    try:
        yield deployment
    finally:
        with store.state(update=True) as state:
            jobs = state.get("deployment_estimate_jobs", {})
            if jobs.get(key, {}).get("token") == token:
                saved = state.get("deployments", {}).get(change_id, {}).get("estimate")
                if catalog_retry and not saved:
                    jobs[key] = {"retry_after": time.time() + ONE_DAY}
                else:
                    jobs.pop(key)


def _estimate_scan_deployments(scan_id: str, today: date, changes: list[dict], resource_costs: dict, billed_subscriptions: set[str]):
    with store.state(update=True) as state:
        if state.get("attempt", {}).get("id") != scan_id:
            return
        records = state.setdefault("deployments", {})
        for change in changes:
            records.setdefault(change["id"], {}).update(change)
        estimated = estimates_by_resource(records.values())
        pending = {deployment_key(row): row for row in sorted(records.values(), key=lambda row: row.get("changed_at", ""))
                   if deployment_key(row) not in estimated}
    detected = {deployment_key(change) for change in changes}
    for key, deployment in pending.items():
        history = resource_costs.get((deployment.get("resource_id"), "USD"), {})
        recent = estimate_from_billing(deployment, history, today) if history and deployment.get("subscription_id") in billed_subscriptions else None
        catalog_retry = recent is None and key in detected and deployment.get("service") in RESOURCE_TYPES
        if recent is None and not catalog_retry:
            continue
        change_id = deployment["id"]
        try:
            with _deployment_estimate_claim(change_id, scan_id=scan_id, catalog_retry=catalog_retry) as claimed:
                estimate = recent if recent is not None else _catalog_estimate(claimed, today, explain=False)
                _save_deployment_forecast(change_id, estimate)
        except (AutomaticEstimateError, HTTPException) as exc:
            logger.debug("Deferred deployment estimate for %s: %s", change_id, exc)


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
        records = state["deployments"]
        latest = records[change_id]
        key = deployment_key(latest)
        if any(row.get("estimate") and deployment_key(row) == key for row in records.values()):
            raise HTTPException(409, "A forecast for this resource is already saved.")
        latest["estimate"] = estimate
    return estimate


@router.post("", status_code=202, dependencies=[Depends(require_operator)])
def request_scan(request: ScanRequest):
    now = time.time()
    with store.state(update=True) as state:
        attempt = state.get("attempt") or {}
        if attempt.get("status") == "queued" or (attempt.get("status") == "running" and now - attempt["started_at"] < SCAN_LEASE):
            raise HTTPException(409, "A predictive scan is already in progress.")
        state["attempt"] = _new_scan(request.period, "manual", now)
    return {"status": "queued"}


@router.put("/schedule", dependencies=[Depends(require_operator)])
def enable_schedule(request: ScanRequest):
    now = time.time()
    with store.state(update=True) as state:
        state.pop("schedule_paused", None)
        state["schedule"] = {"period": request.period, "next_at": now, "ends_at": now + ONE_DAY}
    return scan_status()


@router.delete("/schedule", dependencies=[Depends(require_operator)])
def stop_schedule():
    with store.state(update=True) as state:
        state["schedule_paused"] = True
        state.pop("schedule", None)
    return scan_status()
