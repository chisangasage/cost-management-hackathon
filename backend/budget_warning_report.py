"""Serve the latest locally generated budget warning snapshot to the live workspace."""

import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

REPORT_PATH = Path(__file__).resolve().parents[1] / "data" / "forecasting" / "budget_warnings.json"
MAX_COST_AGE = 2
MAX_BUDGET_AGE = 7
PROJECTED_NEAR_BUDGET_RATIO = Decimal("0.95")
EMPTY_REPORT = {"status": "not_run", "as_of": None, "rows": []}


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
