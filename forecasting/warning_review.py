"""Preserve first budget warnings and compare them with closed-month billing."""

from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256

from forecasting.data import day_range

REPORTED_BILLING_GRACE = timedelta(days=7)


def update_warning_review(state: dict, scan: dict, reported: dict, verified: dict, scanned_at: float, *, demo: bool = False) -> None:
    today = date.fromisoformat(str(scan["forecast_start"]))
    month = today.replace(day=1)
    month_end = (month.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    warnings = state.setdefault("budget_warning_review", {})
    for row in scan["rows"]:
        if row["month_end"] is None or not row.get("budget_data_complete"):
            continue
        key = sha256(f"{row['id']}|{month.isoformat()}".encode()).hexdigest()[:32]
        warning = warnings.get(key)
        if warning is None:
            if (row["status"] != "projected_overrun" or not row["budget"] or
                    row["reported_month_to_date"] >= row["budget"]):
                continue
            warning = warnings[key] = {
                "id": key, "scope_id": row["id"], "subscription": row["subscription"],
                "resource_group": row["resource_group"], "currency": row["currency"],
                "month_start": month.isoformat(), "month_end": month_end.isoformat(),
                "first_seen": today.isoformat(), "budget": row["budget"], "budget_source": row["budget_source"],
                "first_projection": row["month_end"], "model": row["model"],
                "cost_data_through": str(row["cost_data_through"]), "reviewed_at": None,
            }
        warning.update(latest_projection=row["month_end"], latest_scanned_at=scanned_at)

    for warning in warnings.values():
        _compare_billing(warning, today, reported, verified, demo)


def _compare_billing(warning: dict, today: date, reported: dict, verified: dict, demo: bool) -> None:
    end = date.fromisoformat(warning["month_end"])
    if today <= end:
        return
    start = date.fromisoformat(warning["month_start"])
    days = day_range(start, (end - start).days + 1)
    scope_id = warning["scope_id"]
    verified_amounts = verified.get(scope_id, {})
    invoice_verified = all(day in verified_amounts for day in days)
    if invoice_verified:
        amounts, source = verified_amounts, "Invoice-verified Azure costs"
    elif today >= end + REPORTED_BILLING_GRACE and not (warning.get("outcome") or {}).get("invoice_verified"):
        amounts, source = reported.get(scope_id, {}), "Sample billing" if demo else "Azure-reported costs"
        if any(day not in amounts for day in days):
            return
    else:
        return

    budget = Decimal(str(warning["budget"]))
    total = Decimal(0)
    crossing = None
    for day in days:
        total += amounts[day]
        if crossing is None and total >= budget:
            crossing = day
    first_seen = date.fromisoformat(warning["first_seen"])
    warning["outcome"] = {
        "source": source, "invoice_verified": invoice_verified, "actual_spend": float(total),
        "crossed_on": crossing.isoformat() if crossing else None,
        "lead_days": (crossing - first_seen).days if crossing else None,
    }
