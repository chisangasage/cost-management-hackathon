from datetime import date, timedelta
from decimal import Decimal
from statistics import median

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.models import Budget, ChargeLine, Provider, Resource, Subscription
from backend.subscription_records import billing_amount, renewal_status


def latest_date(db: Session) -> date | None:
    return db.scalar(select(func.max(ChargeLine.usage_date)))


def money(value: Decimal | int | float) -> float:
    return round(float(value), 2)


def month_bounds(day: date) -> tuple[date, date]:
    start = day.replace(day=1)
    next_month = date(day.year + (day.month == 12), day.month % 12 + 1, 1)
    return start, next_month


def daily_amounts(db: Session, currency: str, start: date, end: date, variable_only=False, provider: str | None = None,
                  subscription_id: int | None = None) -> dict[date, Decimal]:
    stmt = select(ChargeLine.usage_date, func.sum(ChargeLine.amount)).where(
        ChargeLine.currency == currency,
        ChargeLine.usage_date >= start,
        ChargeLine.usage_date <= end,
    )
    if variable_only:
        stmt = stmt.where(ChargeLine.charge_type == "usage")
    if provider:
        stmt = stmt.join(Provider, Provider.id == ChargeLine.provider_id).where(Provider.name == provider)
    if subscription_id is not None:
        stmt = stmt.where(ChargeLine.subscription_id == subscription_id)
    return {day: amount for day, amount in db.execute(stmt.group_by(ChargeLine.usage_date))}


def cost_summary(db: Session, as_of: date, currency: str) -> dict:
    start, _ = month_bounds(as_of)
    daily = daily_amounts(db, currency, start, as_of)
    total = sum(daily.values(), Decimal(0))
    rows = db.execute(
        select(Provider.name, func.sum(ChargeLine.amount))
        .join(ChargeLine, ChargeLine.provider_id == Provider.id)
        .where(ChargeLine.usage_date >= start, ChargeLine.usage_date <= as_of, ChargeLine.currency == currency)
        .group_by(Provider.name)
    ).all()
    budget = db.scalar(select(Budget).where(Budget.name == "All providers", Budget.currency == currency))
    return {
        "as_of": as_of.isoformat(),
        "data_available": bool(db.scalar(select(func.count()).select_from(ChargeLine).where(ChargeLine.currency == currency)) > 0),
        "currency": currency,
        "month_to_date": money(total),
        "budget": money(budget.monthly_limit) if budget else None,
        "budget_remaining": money(budget.monthly_limit - total) if budget else None,
        "by_provider": [{"provider": name, "amount": money(amount)} for name, amount in sorted(rows)],
        "daily": [{"date": day.isoformat(), "amount": money(amount)} for day, amount in sorted(daily.items())],
        "latest_import_date": latest_date(db).isoformat() if latest_date(db) else None,
        "synthetic": bool(db.scalar(select(func.count()).select_from(ChargeLine).where(ChargeLine.synthetic)) > 0),
    }


def _forecast_variable(history: dict[date, Decimal], as_of: date, future: list[date]) -> tuple[list[Decimal], dict]:
    """Select a baseline using one-step rolling-origin backtests on complete days."""
    training_end = as_of - timedelta(days=1)
    observed = {day: amount for day, amount in history.items() if day <= training_end}
    if not observed:
        return [Decimal(0) for _ in future], {"model": "insufficient data", "model_version": "baseline-v2", "training_start": None, "training_end": None, "backtest_samples": 0, "backtest_mae": None, "backtest_wape": None, "backtest_median_daily_error": None, "interval_coverage": None, "data_quality": "insufficient history"}
    first = min(observed)
    # A calendar day with no usage is zero only inside the known reporting window.
    series = {first + timedelta(days=i): observed.get(first + timedelta(days=i), Decimal(0)) for i in range((training_end - first).days + 1)}
    candidates = {"28-day mean": [], "same weekday": []}
    for target in list(series)[-21:]:
        prior_days = [day for day in series if target - timedelta(days=28) <= day < target]
        if len(prior_days) >= 7:
            mean = sum((series[day] for day in prior_days), Decimal(0)) / len(prior_days)
            candidates["28-day mean"].append((series[target], mean))
        if target - timedelta(days=7) in series:
            candidates["same weekday"].append((series[target], series[target - timedelta(days=7)]))
    eligible = {name: pairs for name, pairs in candidates.items() if len(pairs) >= 7}
    if eligible:
        model = min(eligible, key=lambda name: sum((abs(actual - predicted) for actual, predicted in eligible[name]), Decimal(0)) / len(eligible[name]))
        pairs = eligible[model]
        errors = [abs(actual - predicted) for actual, predicted in pairs]
        mae = sum(errors, Decimal(0)) / len(errors)
        actual_total = sum((abs(actual) for actual, _ in pairs), Decimal(0))
        wape = money(sum(errors, Decimal(0)) / actual_total * 100) if actual_total else None
        sorted_errors = sorted(errors)
        p90_error = sorted_errors[min(len(sorted_errors) - 1, (9 * len(sorted_errors) + 9) // 10 - 1)]
        # Coverage uses only earlier residuals, never a threshold fitted on the target day.
        checks = []
        for index in range(7, len(errors)):
            previous = sorted(errors[:index])
            bound = previous[min(len(previous) - 1, (9 * len(previous) + 9) // 10 - 1)]
            checks.append(errors[index] <= bound)
        coverage = money(100 * sum(checks) / len(checks)) if checks else None
    else:
        model, pairs, mae, wape, p90_error, coverage = "28-day mean", [], None, None, Decimal(0), None
    last_days = [day for day in series if training_end - timedelta(days=27) <= day <= training_end]
    average = sum((series[day] for day in last_days), Decimal(0)) / len(last_days)
    projected = dict(series)
    predictions = []
    # Start at as_of so the selected weekly baseline can propagate through the full horizon.
    for day in [as_of + timedelta(days=i) for i in range((future[-1] - as_of).days + 1)] if future else []:
        prediction = projected.get(day - timedelta(days=7), average) if model == "same weekday" else average
        projected[day] = prediction
        if day in future:
            predictions.append(prediction)
    return predictions, {"model": model, "model_version": "baseline-v2", "training_start": first.isoformat(), "training_end": training_end.isoformat(), "backtest_samples": len(pairs), "backtest_mae": money(mae) if mae is not None else None, "backtest_wape": wape, "backtest_median_daily_error": money(median(errors)) if pairs else None, "interval_coverage": coverage, "daily_p90_error": p90_error, "data_quality": "limited history" if len(series) < 28 else "sufficient for baselines"}


def forecast(db: Session, as_of: date, currency: str, provider: str | None = None) -> dict:
    start, next_month = month_bounds(as_of)
    future = [start + timedelta(days=i) for i in range((next_month - start).days) if start + timedelta(days=i) > as_of]
    actual = sum(daily_amounts(db, currency, start, as_of, provider=provider).values(), Decimal(0))
    history = daily_amounts(db, currency, as_of - timedelta(days=56), as_of, variable_only=True, provider=provider)
    variable, validation = _forecast_variable(history, as_of, future)
    fixed_rows = db.execute(
        select(Subscription).where(Subscription.currency == currency, Subscription.status == "active", Subscription.recurring_amount.is_not(None))
    ).scalars().all()
    known_fixed = Decimal(0)
    billed = set(db.scalars(select(Resource.external_id).join(ChargeLine, ChargeLine.resource_id == Resource.id)
                           .where(ChargeLine.currency == currency, ChargeLine.charge_type == "recurring",
                                  ChargeLine.usage_date >= start, ChargeLine.usage_date <= as_of)))
    for subscription in fixed_rows:
        if subscription.license_key and subscription.license_key in billed:
            continue
        if provider and db.scalar(select(Provider.name).where(Provider.id == subscription.provider_id)) != provider:
            continue
        if subscription.billing_cycle == "monthly" and subscription.renewal_date:
            billing_day = min(subscription.renewal_date.day, (next_month - timedelta(days=1)).day)
            if as_of < date(as_of.year, as_of.month, billing_day) < next_month:
                known_fixed += billing_amount(subscription) or Decimal(0)
        elif subscription.billing_cycle == "annual" and subscription.renewal_date:
            if as_of < subscription.renewal_date < next_month:
                known_fixed += billing_amount(subscription) or Decimal(0)
    variable_remaining = sum(variable, Decimal(0))
    estimate = actual + known_fixed + variable_remaining
    # A conservative empirical band; expose it as an estimate, not calibrated probability.
    spread = validation["daily_p90_error"] * Decimal(len(future)) ** Decimal("0.5") if validation["backtest_samples"] >= 14 else Decimal(0)
    budget = db.scalar(select(Budget).where(Budget.name == (provider or "All providers"), Budget.currency == currency))
    feed_stmt = select(func.max(ChargeLine.usage_date)).where(ChargeLine.currency == currency)
    if provider:
        feed_stmt = feed_stmt.join(Provider, Provider.id == ChargeLine.provider_id).where(Provider.name == provider)
    feed_date = db.scalar(feed_stmt)
    return {
        "as_of": as_of.isoformat(), "period_end": (next_month - timedelta(days=1)).isoformat(),
        "currency": currency, "actual_to_date": money(actual), "known_future_fixed": money(known_fixed),
        "forecast_variable_remaining": money(variable_remaining), "estimate": money(estimate),
        "lower": money(max(Decimal(0), estimate - spread)) if validation["backtest_samples"] >= 14 else None,
        "upper": money(estimate + spread) if validation["backtest_samples"] >= 14 else None,
        "provider": provider, "model": validation["model"], "model_version": validation["model_version"],
        "training_start": validation["training_start"], "training_end": validation["training_end"],
        "backtest_samples": validation["backtest_samples"], "backtest_mae": validation["backtest_mae"],
        "backtest_wape": validation["backtest_wape"], "backtest_median_daily_error": validation["backtest_median_daily_error"],
        "interval_coverage": validation["interval_coverage"], "interval_available": validation["backtest_samples"] >= 14,
        "data_quality": validation["data_quality"],
        "budget": money(budget.monthly_limit) if budget else None,
        "projected_overrun": money(max(Decimal(0), estimate - budget.monthly_limit)) if budget else None,
        "remaining_days": len(future),
        "data_stale": (as_of - feed_date).days > 2 if feed_date else True,
        "feed_date": feed_date.isoformat() if feed_date else None,
        "current_day_provisional": as_of == date.today() and feed_date == as_of,
    }


def recommendations(db: Session, as_of: date, currency: str) -> list[dict]:
    cutoff = as_of - timedelta(days=27)
    rows = db.execute(
        select(Resource, Provider.name, func.sum(ChargeLine.amount))
        .join(Provider, Provider.id == Resource.provider_id)
        .join(ChargeLine, ChargeLine.resource_id == Resource.id)
        .where(ChargeLine.usage_date >= cutoff, ChargeLine.usage_date <= as_of, ChargeLine.currency == currency)
        .group_by(Resource.id, Provider.name)
    ).all()
    result = []
    for resource, provider, spend in rows:
        if resource.utilization_pct is not None and resource.utilization_pct <= 5 and spend > 0:
            result.append({
                "id": f"idle-{resource.id}", "resource_id": resource.external_id, "resource": resource.name,
                "provider": provider, "owner": resource.owner, "kind": "Low utilization",
                "evidence": f"{money(resource.utilization_pct)}% average CPU and {money(spend)} {currency} spend in 28 days",
                "potential_monthly_savings": 0, "cost_exposure_28d": money(spend), "currency": currency,
                "action": "Review CPU, memory, uptime and owner before estimating savings or resizing", "status": "needs_review",
                "synthetic": resource.synthetic,
            })
    return sorted(result, key=lambda item: item["potential_monthly_savings"], reverse=True)


def anomalies(db: Session, as_of: date, currency: str) -> list[dict]:
    daily = daily_amounts(db, currency, as_of - timedelta(days=60), as_of, variable_only=True)
    result = []
    for day in sorted(daily):
        if not as_of - timedelta(days=14) <= day <= as_of:
            continue
        prior = [amount for previous, amount in daily.items() if day - timedelta(days=28) <= previous < day]
        if len(prior) < 14:
            continue
        typical = median(prior)
        deviation = median([abs(amount - typical) for amount in prior])
        threshold = typical + max(3 * deviation, typical * Decimal("0.5"))
        if daily[day] > threshold:
            result.append({"id": f"spike-{day}-{currency}", "date": day.isoformat(), "amount": money(daily[day]), "typical": money(typical), "currency": currency, "ratio": round(float(daily[day] / typical), 1) if typical else None})
    return result


def alerts(db: Session, as_of: date, currency: str) -> list[dict]:
    from backend.intelligence import credit_runway, resource_group_budgets

    summary = cost_summary(db, as_of, currency)
    prediction = forecast(db, as_of, currency)
    result = []
    if summary["budget"] and summary["month_to_date"] >= summary["budget"]:
        result.append({"id": f"budget-100-{as_of:%Y-%m}-{currency}", "severity": "critical", "title": "Budget reached", "detail": "Actual spend has reached the monthly budget."})
    elif summary["budget"] and summary["month_to_date"] >= summary["budget"] * 0.8:
        result.append({"id": f"budget-80-{as_of:%Y-%m}-{currency}", "severity": "warning", "title": "80% of budget used", "detail": "Review the remaining monthly budget."})
    if prediction["projected_overrun"] and not prediction["data_stale"]:
        result.append({"id": f"forecast-overrun-{as_of:%Y-%m}-{currency}", "severity": "warning",
                       "title": "Projected budget overrun", "review_only": True,
                       "detail": f"Forecast exceeds budget by {prediction['projected_overrun']} {currency}."})
    for anomaly in anomalies(db, as_of, currency):
        result.append({"id": anomaly["id"], "severity": "warning", "title": "Unusual daily spend", "detail": f"{anomaly['date']} cost {anomaly['amount']} {currency}, versus a typical {anomaly['typical']} {currency}."})
    for subscription in db.scalars(select(Subscription).where(Subscription.renewal_date.is_not(None))):
        days = (subscription.renewal_date - as_of).days
        if renewal_status(subscription, as_of) in {"due", "overdue"}:
            detail = f"{subscription.name} renews in {days} days." if days >= 0 else f"{subscription.name} renewal decision is {-days} days overdue."
            result.append({"id": f"renewal-{subscription.id}-{subscription.renewal_date}", "severity": "info", "title": "Subscription renewal", "detail": detail})
    budget_status = resource_group_budgets(db, as_of, currency)
    for overall in budget_status["subscription_budgets"]:
        if overall["projected_overrun"] <= 0:
            continue
        result.append({"id": f"subscription-budget-{overall['subscription_id']}-{as_of:%Y-%m}-{currency}",
                       "severity": "critical" if overall["actual_month_to_date"] >= overall["budget"] else "warning",
                       "review_only": overall["actual_month_to_date"] < overall["budget"],
                       "title": "Azure subscription budget risk",
                       "detail": f"{overall['subscription']} is projected at {overall['projected_month_end']} {currency} against its {overall['budget']} {currency} Azure monthly budget."})
    for row in budget_status["groups"]:
        if row["status"] in {"projected_overrun", "over_budget"}:
            source = "Azure budget" if row["budget_source"] == "Azure" else "application fallback"
            projected = row["projected_month_end"]
            detail = f"{row['resource_group']}: {projected if projected is not None else row['actual_month_to_date']} {currency} against {row['budget']} {currency} {source}."
            if row["crossing_date"]:
                detail += f" Projected crossing: {row['crossing_date']}."
            result.append({"id": f"rg-budget-{row['subscription_id']}-{row['resource_group']}-{as_of:%Y-%m}-{currency}",
                           "severity": "critical" if row["status"] == "over_budget" else "warning",
                           "review_only": row["status"] == "projected_overrun",
                           "title": "Resource group budget risk", "detail": detail})
    for pool in credit_runway(db, as_of):
        if pool["status"] == "within_7_days":
            result.append({"id": f"credit-runway-{pool['provider']}-{pool['name']}-{pool['exhaustion_date']}",
                           "severity": "warning", "title": "Credit or quota may run out",
                           "detail": f"{pool['provider']} {pool['name']} may run out on {pool['exhaustion_date']} based on recent consumption."})
    return result
