"""Serve the latest locally generated budget warning snapshot to the live workspace."""

import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from backend.operational import data_directory
from forecasting.accuracy import publish_report

REPORT_PATH = data_directory() / "forecasting" / "budget_warnings.json"
MAX_COST_AGE = 2
MAX_BUDGET_AGE = 7
PROJECTED_NEAR_BUDGET_RATIO = Decimal("0.95")
EMPTY_REPORT = {"status": "not_run", "as_of": None, "rows": []}


def publish_scan_warnings(today: date, scan: dict):
    if scan["period"] != 30:
        return
    rows = []
    approved = 0
    for entry in scan["rows"]:
        if entry.get("budget_source") != "Azure budget":
            continue
        approved += 1
        error = entry.get("wape_pct")
        projected, limit = entry.get("month_end"), entry.get("budget")
        if error is None or error > 15 or projected is None or not limit or not entry.get("budget_data_complete"):
            continue
        if entry["status"] not in {"projected_overrun", "projected_near_budget"}:
            continue
        reported = entry["reported_month_to_date"]
        rows.append({
            "id": entry["id"], "subscription_id": entry["subscription_id"], "subscription_name": entry["subscription"],
            "resource_group": entry["resource_group"], "currency": entry["currency"], "budget": limit,
            "budget_name": entry["budget_source"], "budget_synced_on": today.isoformat(), "model": entry["model"],
            "holdout_wape_pct": error, "cost_data_through": str(entry["cost_data_through"]), "billing_provisional": True,
            "reported_spend": reported, "projected_spend": projected, "overrun": round(max(0, projected - limit), 2),
            "crossing_date": str(entry["crossing_date"]) if entry.get("crossing_date") else None,
            "status": "budget_reached" if reported >= limit else entry["status"], "reason": None,
            "top_services": entry.get("top_services", []),
        })
    publish_report(REPORT_PATH, {"status": "current", "as_of": today.isoformat(), "approved_budgets": approved, "rows": rows})


def budget_warning_report(today: date, path: Path = REPORT_PATH) -> dict:
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
        snapshot_date = date.fromisoformat(report["as_of"])
        if (
            snapshot_date > today
            or snapshot_date.replace(day=1) != today.replace(day=1)
            or today - snapshot_date > timedelta(days=1)
        ):
            return {**report, "status": "stale", "rows": []}
        rows = []
        for row in report["rows"]:
            if row["projected_spend"] is not None:
                if (today - date.fromisoformat(row["cost_data_through"])).days > MAX_COST_AGE:
                    row = {**row, "status": "stale_costs", "projected_spend": None, "overrun": None,
                           "crossing_date": None, "reason": "Refresh costs before relying on this forecast."}
                elif (today - date.fromisoformat(row["budget_synced_on"])).days > MAX_BUDGET_AGE:
                    row = {**row, "status": "stale_budget", "projected_spend": None, "overrun": None,
                           "crossing_date": None, "reason": "Refresh the Azure budget before relying on this forecast."}
            rows.append(row)
    except (OSError, ValueError, KeyError, TypeError):
        return EMPTY_REPORT
    return {**report, "status": "current", "rows": rows}
