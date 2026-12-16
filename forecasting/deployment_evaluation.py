"""Freeze paired forecasts at estimate time and score them against settled Azure costs."""

from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal

from forecasting.data import day_range


def deployment_key(deployment: dict) -> str:
    return (deployment.get("resource_id") or deployment["id"]).casefold()


def estimates_by_resource(deployments) -> dict[str, dict]:
    estimated = [row for row in deployments if row.get("estimate")]
    estimated.sort(key=lambda row: (row["estimate"]["as_of"], row.get("changed_at", "")))
    return {deployment_key(row): row for row in estimated}


def freeze_estimate(deployment: dict, quote: dict, today: date) -> dict:
    candidate = deployment.get("baseline") or {}
    baseline = candidate if candidate.get("as_of") == today.isoformat() and candidate.get("first_30_days") is not None else None
    return {
        "as_of": today.isoformat(), "end": (today + timedelta(days=29)).isoformat(),
        "baseline": baseline, "quote": quote,
        "combined_30_days": round(baseline["first_30_days"] + quote["first_30_days"], 2) if baseline else None,
    }


def estimate_from_billing(deployment: dict, history: dict[date, Decimal], today: date) -> dict | None:
    """Project a resource's own USD costs from recent complete billing days."""
    first_eligible = today - timedelta(days=37)
    if deployment["change_type"] == "Create":
        first_eligible = max(first_eligible, date.fromisoformat(deployment["changed_on"]) + timedelta(days=1))
    latest = max((day for day in history if first_eligible <= day < today), default=None)
    if latest is None or (today - latest).days > 7:
        return None
    days = []
    for offset in range(30):
        day = latest - timedelta(days=offset)
        if day < first_eligible or day not in history:
            break
        days.append(day)
    if len(days) < 7:
        return None
    actual = sum((history[day] for day in days), Decimal(0))
    if actual <= 0:
        return None
    monthly = actual * 30 / len(days)
    quote = {"first_30_days": float(round(monthly, 2)), "budget_comparison": None,
             "billing_basis": {"from": days[-1], "through": latest, "days": len(days), "amount": float(round(actual, 2))}}
    return {**freeze_estimate({}, quote, today), "automatic": True, "additional": False}


def reconcile_forecast(deployment: dict, actuals: dict[date, Decimal]) -> dict:
    forecast = deployment["estimate"]
    baseline = forecast["baseline"]
    result = dict(deployment.get("evaluation") or {})
    as_of = date.fromisoformat(forecast["as_of"])
    days = day_range(as_of, 30)
    if baseline and all(day in actuals for day in days):
        billed = round(sum(actuals[day] for day in days), 2)
        result.update(actual_30_days=float(billed),
                      baseline_error=round(abs(float(billed) - baseline["first_30_days"]), 2),
                      combined_error=round(abs(float(billed) - forecast["combined_30_days"]), 2))

    comparison = forecast["quote"]["budget_comparison"]
    if comparison is None:
        return result
    budget = Decimal(str(comparison["budget"]))
    month = day_range(as_of.replace(day=1), monthrange(as_of.year, as_of.month)[1])
    if any(day not in actuals for day in month):
        return result

    cumulative = Decimal(0)
    crossing = None
    for day in month:
        cumulative += actuals[day]
        if cumulative >= budget and crossing is None:
            crossing = day
    over_budget = cumulative >= budget
    history_alert = bool(baseline and baseline["month_end"] >= comparison["budget"])
    combined_alert = comparison["status"] == "over_budget"
    lead = max(0, (crossing - as_of).days) if crossing and over_budget else None
    result.update(actual_month_end=float(round(cumulative, 2)), budget_reached=over_budget,
                  history_lead_days=lead if history_alert else None, combined_lead_days=lead if combined_alert else None,
                  history_false_alert=history_alert and not over_budget, combined_false_alert=combined_alert and not over_budget)
    return result


def update_deployment_evidence(state: dict, changes: list[dict], actuals: dict, *, reported: dict | None = None,
                               resource_reported: dict | None = None, resource_settled: dict | None = None) -> None:
    records = state.setdefault("deployments", {})
    for change in changes:
        records.setdefault(change["id"], {}).update(change)
    for deployment in records.values():
        estimate = deployment.get("estimate")
        if not estimate:
            continue
        scope_id = deployment["scope_id"]
        evaluation = reconcile_forecast(deployment, actuals.get(scope_id, {}))
        start = date.fromisoformat(estimate["as_of"])
        window = day_range(start, 30)
        resource_key = (deployment.get("resource_id", ""), "USD")
        matches_resource_total = deployment.get("change_type") == "Create" or estimate.get("additional") is False
        scope = "resource group" if estimate.get("baseline") else "deployment"
        observed = (reported or {}).get(scope_id, {}) if estimate.get("baseline") else (
            (resource_reported or {}).get(resource_key, {}) if matches_resource_total else {}
        )
        values = [observed[day] for day in window if day in observed]
        if values:
            evaluation.update(reported_scope=scope, reported_days=len(values), reported_cost=float(round(sum(values), 2)))
        if matches_resource_total:
            billed = (resource_settled or {}).get(resource_key, {})
            if all(day in billed for day in window):
                actual = round(sum(billed[day] for day in window), 2)
                forecast = Decimal(str(estimate["quote"]["first_30_days"]))
                evaluation.update(resource_actual_30_days=float(actual), resource_error=float(round(abs(actual - forecast), 2)))
        deployment["evaluation"] = evaluation


def comparison_summary(deployments: list[dict]) -> dict:
    eligible = [item for item in deployments if "actual_30_days" in (item.get("evaluation") or {})]
    last_end = {}
    matched = []
    for item in sorted(eligible, key=lambda row: (row["estimate"]["as_of"], row["id"])):
        scope = item["scope_id"]
        if item["estimate"]["as_of"] <= last_end.get(scope, ""):
            continue
        last_end[scope] = item["estimate"]["end"]
        matched.append(item["evaluation"])
    denominator = sum(abs(item["actual_30_days"]) for item in matched)
    return {
        "paired_windows": len(matched),
        "baseline_wape": round(100 * sum(item["baseline_error"] for item in matched) / denominator, 2) if denominator else None,
        "combined_wape": round(100 * sum(item["combined_error"] for item in matched) / denominator, 2) if denominator else None,
    }
