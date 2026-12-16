"""Evidence-backed intelligence views; unknown inputs stay unknown."""

import os
import re
from datetime import date, timedelta
from decimal import Decimal
from math import ceil

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.logic import _forecast_variable, daily_amounts, forecast, money, month_bounds
from backend.models import Budget, ChargeLine, CreditPool, IngestionRun, Provider, Resource, ScopedBudget, SourceSnapshot, Subscription, UsageDaily
from backend.subscription_records import billing_amount


def allocation(db: Session, as_of: date, currency: str, dimension: str, *, departments: tuple[str, ...] | None = None) -> dict:
    if dimension not in {"client", "project", "department", "owner"}:
        raise ValueError("dimension must be client, project, department or owner")
    start, _ = month_bounds(as_of)
    attribute = getattr(Resource, dimension)
    query = (
        select(attribute, func.sum(ChargeLine.amount), func.count(ChargeLine.id))
        .select_from(ChargeLine)
        .outerjoin(Resource, Resource.id == ChargeLine.resource_id)
        .where(ChargeLine.currency == currency, ChargeLine.usage_date >= start, ChargeLine.usage_date <= as_of)
        .group_by(attribute)
    )
    if departments is not None:
        query = query.where(Resource.department.in_(departments))
    rows = db.execute(query).all()
    total_abs = sum((abs(amount) for _, amount, _ in rows), Decimal(0))
    assigned_abs = sum((abs(amount) for label, amount, _ in rows if label), Decimal(0))
    return {
        "dimension": dimension, "currency": currency, "period_start": start.isoformat(), "as_of": as_of.isoformat(),
        "assigned_share_pct": money(assigned_abs / total_abs * 100) if total_abs else None,
        "groups": [{"name": label or "Unallocated", "amount": money(amount), "charge_count": count} for label, amount, count in sorted(rows, key=lambda row: abs(row[1]), reverse=True)],
    }


def _future_fixed(db: Session, currency: str, days: list[date], provider: str | None) -> Decimal:
    if not days:
        return Decimal(0)
    stmt = select(Subscription, Provider.name).join(Provider, Provider.id == Subscription.provider_id).where(
        Subscription.currency == currency, Subscription.status == "active",
        Subscription.recurring_amount.is_not(None), Subscription.renewal_date.is_not(None)
    )
    if provider:
        stmt = stmt.where(Provider.name == provider)
    total = Decimal(0)
    for subscription, _ in db.execute(stmt):
        renewal = subscription.renewal_date
        for day in days:
            if day < renewal:
                continue
            month_last = (month_bounds(day)[1] - timedelta(days=1)).day
            billing_day = min(renewal.day, month_last)
            due = day.day == billing_day and (subscription.billing_cycle == "monthly" or (subscription.billing_cycle == "annual" and day.month == renewal.month))
            if due:
                total += billing_amount(subscription) or Decimal(0)
    return total


def spend_horizons(db: Session, as_of: date, currency: str, provider: str | None = None) -> dict:
    next_month, following_month = month_bounds(month_bounds(as_of)[1])
    windows = {
        "daily": ([as_of + timedelta(days=1)], 14),
        "weekly": ([as_of + timedelta(days=i) for i in range(1, 8)], 28),
        "next_month": ([next_month + timedelta(days=i) for i in range((following_month - next_month).days)], 60),
        "annual": ([as_of + timedelta(days=i) for i in range(1, 366)], 180),
    }
    history = daily_amounts(db, currency, as_of - timedelta(days=365), as_of - timedelta(days=1), variable_only=True, provider=provider)
    first = min(history) if history else None
    calendar_days = (as_of - first).days if first else 0
    observed_days = len(history)
    coverage = observed_days / calendar_days if calendar_days else 0
    result = []
    for horizon, (future, minimum_days) in windows.items():
        row = {"horizon": horizon, "start": future[0].isoformat(), "end": future[-1].isoformat(), "currency": currency, "provider": provider,
               "training_calendar_days": calendar_days, "observed_days": observed_days, "minimum_days": minimum_days}
        if calendar_days < minimum_days or coverage < 0.9:
            row.update({"available": False, "reason": "Insufficient continuous history", "estimate": None})
        else:
            variable, evidence = _forecast_variable(history, as_of, future)
            fixed = _future_fixed(db, currency, future, provider)
            row.update({"available": True, "estimate": money(sum(variable, Decimal(0)) + fixed), "variable": money(sum(variable, Decimal(0))),
                        "known_fixed": money(fixed), "model": evidence["model"], "model_version": evidence["model_version"],
                        "daily_backtest_mae": evidence["backtest_mae"], "daily_backtest_wape": evidence["backtest_wape"],
                        "daily_backtest_samples": evidence["backtest_samples"]})
        result.append(row)
    return {"as_of": as_of.isoformat(), "currency": currency, "provider": provider, "horizons": result}


def credit_runway(db: Session, as_of: date) -> list[dict]:
    rows = db.execute(select(CreditPool, Provider.name).join(Provider, Provider.id == CreditPool.provider_id)).all()
    result = []
    for pool, provider in rows:
        base = {"id": pool.id, "name": pool.name, "provider": provider, "remaining": money(pool.remaining), "unit": pool.unit,
                "balance_as_of": pool.balance_as_of.isoformat(), "source": pool.source}
        if pool.balance_as_of > as_of or (as_of - pool.balance_as_of).days > 2:
            base.update({"status": "balance_stale", "daily_consumption": None, "exhaustion_date": None})
            result.append(base)
            continue
        if pool.remaining == 0:
            result.append({**base, "status": "within_7_days", "daily_consumption": None, "days_remaining": 0,
                           "exhaustion_date": pool.balance_as_of.isoformat()})
            continue
        start = as_of - timedelta(days=28)
        if pool.usage_metric:
            query = select(UsageDaily.usage_date, func.sum(UsageDaily.quantity)).join(Resource, Resource.id == UsageDaily.resource_id).join(Provider, Provider.id == Resource.provider_id).where(
                Provider.name == provider, UsageDaily.metric == pool.usage_metric, UsageDaily.unit == pool.unit,
                UsageDaily.usage_date >= start, UsageDaily.usage_date < as_of,
            )
            if pool.resource_external_id:
                query = query.where(Resource.external_id == pool.resource_external_id)
        elif len(pool.unit) == 3 and pool.unit.isalpha():
            query = select(ChargeLine.usage_date, func.sum(ChargeLine.amount)).join(Provider, Provider.id == ChargeLine.provider_id).where(
                Provider.name == provider, ChargeLine.currency == pool.unit.upper(), ChargeLine.charge_type == "usage",
                ChargeLine.usage_date >= start, ChargeLine.usage_date < as_of,
            )
            if pool.resource_external_id:
                query = query.join(Resource, Resource.id == ChargeLine.resource_id).where(Resource.external_id == pool.resource_external_id)
        else:
            base.update({"status": "matching_usage_required", "daily_consumption": None, "exhaustion_date": None})
            result.append(base)
            continue
        history = db.execute(query.group_by(query.selected_columns[0])).all()
        if not history:
            base.update({"status": "matching_usage_required", "daily_consumption": None, "exhaustion_date": None})
        else:
            days = max(1, min(28, (as_of - min(day for day, _ in history)).days))
            if days < 7 or len(history) < 7 or (as_of - max(day for day, _ in history)).days > 3:
                base.update({"status": "insufficient_history", "daily_consumption": None, "exhaustion_date": None})
            else:
                rate = sum((amount for _, amount in history), Decimal(0)) / days
                if rate <= 0:
                    base.update({"status": "no_positive_consumption", "daily_consumption": money(rate), "exhaustion_date": None})
                else:
                    elapsed = (as_of - pool.balance_as_of).days
                    days_left = max(0, ceil(pool.remaining / rate) - elapsed) if pool.remaining > 0 else 0
                    base.update({"status": "within_7_days" if days_left <= 7 else "projected", "daily_consumption": money(rate),
                                 "days_remaining": days_left, "exhaustion_date": (as_of + timedelta(days=days_left)).isoformat()})
        result.append(base)
    return result


def readiness(db: Session) -> dict:
    resources = db.scalar(select(func.count()).select_from(Resource)) or 0
    def count(where):
        return db.scalar(select(func.count()).select_from(Resource).where(where)) or 0
    return {
        "resources": resources,
        "resource_metadata_coverage_pct": money(100 * count(Resource.kind != "unknown") / resources) if resources else None,
        "project_tag_coverage_pct": money(100 * count(Resource.project.is_not(None)) / resources) if resources else None,
        "department_tag_coverage_pct": money(100 * count(Resource.department.is_not(None)) / resources) if resources else None,
        "client_tag_coverage_pct": money(100 * count(Resource.client.is_not(None)) / resources) if resources else None,
        "owner_tag_coverage_pct": money(100 * count(Resource.owner.is_not(None)) / resources) if resources else None,
        "usage_records": db.scalar(select(func.count()).select_from(UsageDaily)) or 0,
        "budgets": db.scalar(select(func.count()).select_from(Budget)) or 0,
        "provider_budgets": db.scalar(select(func.count()).select_from(ScopedBudget)) or 0,
        "credit_pools": db.scalar(select(func.count()).select_from(CreditPool)) or 0,
        "renewal_dates": db.scalar(select(func.count()).select_from(Subscription).where(Subscription.renewal_date.is_not(None))) or 0,
        "imported_sources": db.scalars(select(IngestionRun.source).where(IngestionRun.status == "success").distinct()).all(),
    }


def resource_group_budgets(db: Session, as_of: date, currency: str = "USD") -> dict:
    """Evaluate each resource group against the budget for its Azure subscription."""
    accounts = db.scalars(select(Subscription).join(Provider).where(Provider.name == "Azure",
        Subscription.external_account_id.is_not(None)).order_by(Subscription.name, Subscription.id)).all()
    groups, budgets = [], []
    for account in accounts:
        scoped_groups, overall = _account_budgets(db, as_of, currency, account)
        groups.extend(scoped_groups)
        if overall:
            budgets.append(overall)
    configured = os.getenv("ZIG_AZURE_SUBSCRIPTION_ID", "").lower()
    primary = next((row for row in budgets if row["subscription_id"] == configured), budgets[0] if len(budgets) == 1 else None)
    return {"as_of": as_of.isoformat(), "currency": currency, "groups": groups, "subscription_budget": primary,
            "subscription_budgets": budgets}


def _account_budgets(db: Session, as_of: date, currency: str, account: Subscription):
    subscription_id = account.external_account_id
    snapshot = db.get(SourceSnapshot, f"azure:{subscription_id}")
    fallback = currency == "USD" and (snapshot.evidence.get("budgets") == "current" if snapshot else
                                      os.getenv("ZIG_EXTERNAL_WORKER") != "1")
    scope_prefix = f"/subscriptions/{subscription_id}/"
    pattern = re.compile(r"/resourcegroups/([^/]+)", re.IGNORECASE)
    groups = set()
    for external_id in db.scalars(select(Resource.external_id).where(Resource.subscription_id == account.id)):
        match = pattern.search(external_id)
        if match and external_id.lower().startswith(scope_prefix):
            groups.add(match.group(1).lower())
    budget_rows = db.scalars(select(ScopedBudget).where(ScopedBudget.subscription_id == account.id, ScopedBudget.currency == currency)).all()
    rg_budgets = {}
    subscription_budgets = []
    for budget in budget_rows:
        if budget.scope_type == "resource_group":
            rg_budgets.setdefault(budget.scope_key, []).append(budget)
            groups.add(budget.scope_key)
        elif budget.scope_type == "subscription":
            subscription_budgets.append(budget)
    month_start, month_end = month_bounds(as_of)
    future = [month_start + timedelta(days=i) for i in range((month_end - month_start).days) if month_start + timedelta(days=i) > as_of]
    grouped_history = {group: {} for group in groups}
    rows = db.execute(
        select(Resource.external_id, ChargeLine.usage_date, ChargeLine.amount, ChargeLine.charge_type)
        .select_from(ChargeLine).join(Resource, Resource.id == ChargeLine.resource_id)
        .where(ChargeLine.subscription_id == account.id, ChargeLine.currency == currency,
               ChargeLine.usage_date >= as_of - timedelta(days=56), ChargeLine.usage_date <= as_of)
    )
    for resource_id, day, amount, charge_type in rows:
        match = pattern.search(resource_id)
        if not match:
            continue
        group = match.group(1).lower()
        grouped_history.setdefault(group, {})
        if charge_type == "usage":
            grouped_history[group][day] = grouped_history[group].get(day, Decimal(0)) + amount
    output = []
    for group in sorted(groups):
        historical = grouped_history.get(group, {})
        actual = sum((amount for day, amount in historical.items() if month_start <= day <= as_of), Decimal(0))
        budgets = rg_budgets.get(group, [])
        selected = min(budgets, key=lambda budget: budget.monthly_limit) if budgets else None
        limit = selected.monthly_limit if selected else Decimal(500) if fallback else None
        source = "Azure" if selected else "fallback" if fallback else None
        complete_days = [day for day in historical if day < as_of]
        enough = len(complete_days) >= 7 and (as_of - min(complete_days)).days >= 14 if complete_days else False
        projected_total = crossing_date = None
        if enough and future:
            predictions, evidence = _forecast_variable(historical, as_of, future)
            running = actual
            for day, predicted in zip(future, predictions):
                running += predicted
                if limit is not None and crossing_date is None and running >= limit:
                    crossing_date = day.isoformat()
            projected_total = running
        status = ("budget_unavailable" if limit is None else "over_budget" if actual >= limit else
                  "forecast_unavailable" if projected_total is None else "projected_overrun" if projected_total >= limit else "within_budget")
        output.append({"resource_group": group, "subscription_id": subscription_id, "subscription": account.name,
                       "budget": money(limit) if limit is not None else None, "budget_source": source, "budget_name": selected.name if selected else None,
                       "actual_month_to_date": money(actual), "projected_month_end": money(projected_total) if projected_total is not None else None,
                       "projected_overrun": money(max(Decimal(0), projected_total - limit)) if projected_total is not None and limit is not None else None,
                       "crossing_date": crossing_date, "status": status, "currency": currency})
    overall = None
    if subscription_budgets:
        selected = min(subscription_budgets, key=lambda budget: budget.monthly_limit)
        history = daily_amounts(db, currency, as_of - timedelta(days=56), as_of, subscription_id=account.id)
        actual = sum((amount for day, amount in history.items() if day >= month_start), Decimal(0))
        projected, _ = _forecast_variable(history, as_of, future)
        estimate = actual + sum(projected, Decimal(0))
        overall = {"name": selected.name, "budget": money(selected.monthly_limit), "actual_month_to_date": money(actual),
                   "projected_month_end": money(estimate), "projected_overrun": money(max(Decimal(0), estimate - selected.monthly_limit)),
                   "currency": currency, "source": "Azure", "subscription_id": subscription_id, "subscription": account.name}
    return output, overall


def resource_usage_forecast(db: Session, as_of: date, resource_external_id: str, metric: str, unit: str) -> dict:
    resource = db.scalar(select(Resource).where(Resource.external_id == resource_external_id))
    if resource is None:
        raise ValueError("Resource is not in the authorized inventory")
    rows = db.execute(select(UsageDaily.usage_date, UsageDaily.quantity).where(
        UsageDaily.resource_id == resource.id, UsageDaily.metric == metric, UsageDaily.unit == unit,
        UsageDaily.usage_date >= as_of - timedelta(days=365), UsageDaily.usage_date < as_of,
    )).all()
    history = {day: amount for day, amount in rows}
    calendar_days = (as_of - min(history)).days if history else 0
    coverage = len(history) / calendar_days if calendar_days else 0
    output = []
    for name, days, minimum in (("daily", 1, 14), ("weekly", 7, 28), ("monthly", 30, 60), ("six_months", 183, 180)):
        future = [as_of + timedelta(days=i) for i in range(1, days + 1)]
        if calendar_days < minimum or coverage < 0.9:
            output.append({"horizon": name, "available": False, "forecast_quantity": None, "reason": "Insufficient continuous usage history", "minimum_days": minimum})
        else:
            predicted, evidence = _forecast_variable(history, as_of, future)
            is_gauge = metric == "cpu-percent" and unit == "percent"
            value = sum(predicted, Decimal(0)) / len(predicted) if is_gauge else sum(predicted, Decimal(0))
            output.append({"horizon": name, "available": True, "forecast_quantity": round(float(value), 4),
                           "aggregation": "mean" if is_gauge else "sum", "model": evidence["model"], "daily_backtest_wape": evidence["backtest_wape"]})
    return {"resource_id": resource_external_id, "metric": metric, "unit": unit, "as_of": as_of.isoformat(),
            "observed_days": len(history), "horizons": output}


def client_onboarding_scenario(as_of: date, daily_variable: Decimal, monthly_fixed: Decimal, one_time: Decimal, months: int, currency: str) -> dict:
    if min(daily_variable, monthly_fixed, one_time) < 0 or not 1 <= months <= 12:
        raise ValueError("Costs must be nonnegative and months must be between 1 and 12")
    end = date(as_of.year + ((as_of.month - 1 + months) // 12), ((as_of.month - 1 + months) % 12) + 1, 1)
    days = (end - as_of).days
    variable = daily_variable * days
    fixed = monthly_fixed * months
    return {"as_of": as_of.isoformat(), "through": (end - timedelta(days=1)).isoformat(), "months": months,
            "currency": currency, "assumptions": {"additional_daily_variable": money(daily_variable), "additional_monthly_fixed": money(monthly_fixed), "one_time": money(one_time)},
            "incremental_variable": money(variable), "incremental_fixed": money(fixed), "incremental_total": money(variable + fixed + one_time),
            "method": "Input-based scenario; no demand or price inference"}
