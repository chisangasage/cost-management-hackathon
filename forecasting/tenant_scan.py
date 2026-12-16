"""Forecast resource group spend from the current Azure tenant scan."""

import os
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from math import isfinite
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from backend.budget_warning_report import MAX_BUDGET_AGE, PROJECTED_NEAR_BUDGET_RATIO
from forecasting.azure_actual_export import read_actual_export
from forecasting.azure_billing import billing_store
from forecasting.azure_tenant import ScanError, SubscriptionScan, scan_tenant
from forecasting.backtest import BASELINE_METHODS, ForecastInput, baseline
from forecasting.budget_warnings import approved_budgets
from forecasting.chronos import ChronosCPU
from forecasting.data import Scope, load_dataset
from forecasting.deployment_evaluation import deployment_key

from backend.operational import data_directory

DATA_ROOT = data_directory()
MAX_HISTORY = 120
MIN_HISTORY = 28
MAX_COST_AGE = 7


def _saved_costs() -> tuple[dict, dict]:
    for coverage in sorted(DATA_ROOT.glob("azure_cost_training_*_coverage.csv"), reverse=True):
        costs = coverage.with_name(coverage.name.removesuffix("_coverage.csv") + ".csv")
        if not costs.is_file():
            continue
        try:
            dataset = load_dataset(costs, coverage)
        except (OSError, ValueError):
            continue
        observed = {scope: {**dataset.series.get(scope, {}), **dataset.provisional_series.get(scope, {})}
                    for scope in dataset.series.keys() | dataset.provisional_series.keys()}
        return observed, dataset.series
    return {}, {}


def _merge_daily(base: dict, newer: dict) -> dict:
    return {scope: {**base.get(scope, {}), **newer.get(scope, {})} for scope in base.keys() | newer.keys()}


def _cached_budgets(today: date) -> dict:
    from backend.database import SessionLocal

    try:
        with SessionLocal() as session:
            return {row.scope: row.amount for row in approved_budgets(session)
                    if 0 <= (today - row.synced_on).days <= MAX_BUDGET_AGE}
    except SQLAlchemyError:
        return {}


def _monthly_budgets(records: list[dict], today: date) -> dict[str, list[tuple[Decimal, str | None]]]:
    amounts = defaultdict(list)
    for record in records:
        path = record.get("id", "").casefold().split("/")
        if len(path) < 7 or path[3] != "resourcegroups":
            continue
        props = record.get("properties", {})
        if props.get("timeGrain") != "Monthly" or props.get("category") != "Cost" or props.get("filter"):
            continue
        interval = props.get("timePeriod", {})
        if interval.get("startDate", "")[:10] > today.isoformat() or interval.get("endDate", "9999")[:10] < today.isoformat():
            continue
        amount = Decimal(str(props.get("amount", 0)))
        currency = props.get("currentSpend", {}).get("unit")
        if amount.is_finite() and amount > 0:
            amounts[path[4]].append((amount, currency.upper() if currency else None))
    return amounts


def _choose_budget(scope: Scope, currencies: set[str], budgets: list[tuple[Decimal, str | None]],
                   cached: dict, listing_available: bool) -> tuple[Decimal | None, str | None]:
    active = [amount for amount, currency in budgets if currency == scope.currency
              or (currency is None and currencies == {scope.currency})]
    if active:
        return min(active), "Azure budget"
    if not listing_available and scope in cached:
        return cached[scope], "Saved Azure budget"
    if listing_available and not budgets and scope.currency == "USD":
        return Decimal(500), "Workspace default"
    return None, None


def _history(amounts: dict[date, Decimal], origin: date | None) -> tuple[date, ...]:
    days = []
    if origin is not None:
        for offset in range(MAX_HISTORY):
            day = origin - timedelta(days=offset)
            if day not in amounts:
                break
            days.append(day)
    return tuple(reversed(days))


def _method(item_id: str, dates: tuple[date, ...], costs: tuple[float, ...], period: int, chronos: ChronosCPU | None):
    models = {name: lambda ctx, days, name=name: baseline(ctx.costs, days, name) for name in BASELINE_METHODS}
    if chronos is not None and len(costs) >= 90:
        models["Chronos-2"] = chronos.predict
    holdout = costs[-period:]
    denominator = sum(abs(value) for value in holdout)
    scores = {}
    if len(costs) >= MIN_HISTORY + period and denominator:
        context = ForecastInput(item_id, dates[:-period], costs[:-period])
        for name, predict in models.items():
            try:
                points = predict(context, period)
                if len(points) == period and all(isfinite(point.p50) for point in points):
                    scores[name] = 100 * sum(abs(point.p50 - actual) for point, actual in zip(points, holdout)) / denominator
            except (RuntimeError, ValueError, OSError):
                if name != "Chronos-2":
                    raise
    chosen = min(scores, key=scores.get) if scores else BASELINE_METHODS[0]
    return chosen, scores.get(chosen), models[chosen]


def project_group(scope: Scope, amounts: dict[date, Decimal], today: date, period: int, budget: Decimal | None,
                  chronos: ChronosCPU | None, *, source_available: bool, prefer_chronos: bool = False) -> dict:
    origin = max((day for day in amounts if day < today), default=None)
    days = _history(amounts, origin)
    result = {"status": "insufficient_history" if source_available else "billing_unavailable",
              "cost_data_through": origin, "history_days": len(days), "forecast": None, "month_end": None,
              "model": None, "wape_pct": None}
    if origin is not None and (today - origin).days > MAX_COST_AGE:
        return {**result, "status": "stale_history"}
    if len(days) < MIN_HISTORY:
        return result
    costs = tuple(float(amounts[day]) for day in days)
    if prefer_chronos and chronos is not None and len(days) >= 90:
        chosen, wape, predict = "Chronos-2", None, chronos.predict
    else:
        chosen, wape, predict = _method(scope.item_id, days, costs, period, chronos)
    start = today.replace(day=1)
    month_end = (start.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    gap = (today - origin).days - 1
    month_days = max(0, (month_end - origin).days)
    context = ForecastInput(scope.item_id, days, costs)
    steps = max(period + gap, month_days)
    try:
        projected = predict(context, steps)
        if len(projected) != steps or any(not isfinite(point.p50) for point in projected):
            raise ValueError("The model returned an incomplete forecast.")
    except (RuntimeError, ValueError, OSError):
        chosen, wape = BASELINE_METHODS[0], None
        projected = baseline(costs, steps, chosen)
    forecast = sum(point.p50 for point in projected[gap:gap + period])
    month_to_date = sum(amounts[day] for day in days if day >= start)
    budget_data_complete = days[0] <= start
    projected_month = float(month_to_date) + sum(point.p50 for point in projected[:month_days])
    status = "forecast_ready"
    crossing = None
    if budget is not None and budget_data_complete:
        ratio = Decimal(str(projected_month)) / budget
        if ratio >= 1:
            status = "projected_overrun"
        elif ratio >= PROJECTED_NEAR_BUDGET_RATIO:
            status = "projected_near_budget"
        running = Decimal(0)
        month_values = [(day, amounts[day]) for day in days if day >= start]
        month_values.extend((origin + timedelta(days=index), Decimal(str(point.p50)))
                            for index, point in enumerate(projected[:month_days], start=1))
        for day, amount in month_values:
            if day >= start:
                running += amount
                if running >= budget:
                    crossing = day
                    break
    return {**result, "status": status, "forecast": round(forecast, 2), "month_end": round(projected_month, 2),
            "model": chosen, "wape_pct": round(wape, 2) if wape is not None else None,
            "budget_data_complete": budget_data_complete, "reported_month_to_date": float(month_to_date),
            "crossing_date": crossing}


def _subscription_rows(account: SubscriptionScan, archive: dict, cached: dict, today: date, period: int,
                       chronos: ChronosCPU | None) -> list[dict]:
    drivers = defaultdict(lambda: defaultdict(Decimal))
    for (resource, currency), amounts in account.resource_costs.items():
        parts = resource.casefold().split("/")
        if len(parts) > 6 and parts[3] == "resourcegroups" and parts[5] == "providers":
            drivers[parts[4], currency][parts[6]] += sum((value for day, value in amounts.items()
                                                        if today.replace(day=1) <= day < today), Decimal(0))
    if account.groups is None:
        return []
    live = account.costs is not None
    costs = _account_costs(account, archive)
    currencies = {scope.currency for scope in costs}
    budgets = _monthly_budgets(account.budgets or [], today)
    scopes_for_group = defaultdict(list)
    for scope in costs:
        scopes_for_group[scope.resource_group].append(scope)
    rows = []
    for group in account.groups:
        name = group["name"]
        key = name.casefold()
        scopes = sorted(scopes_for_group[key], key=lambda scope: scope.currency)
        if not scopes:
            scopes = [Scope(account.subscription_id, key, next(iter(currencies)) if len(currencies) == 1 else "")]
        for scope in scopes:
            amounts = costs.get(scope, {})
            budget, budget_source = _choose_budget(scope, currencies, budgets[key], cached, account.budgets is not None)
            result = project_group(scope, amounts, today, period, budget, chronos, source_available=live or bool(amounts))
            top = sorted(drivers[key, scope.currency].items(), key=lambda item: item[1], reverse=True)[:3]
            rows.append({**result, "id": scope.item_id, "resource_group": name, "subscription": account.name,
                         "subscription_id": account.subscription_id,
                         "currency": scope.currency or None, "budget": float(budget) if budget else None,
                         "budget_source": budget_source, "cost_source": _account_cost_source(account, scope, bool(amounts)),
                         "top_services": [{"service": service, "cost": round(float(value), 2)} for service, value in top if value > 0]})
    return rows


def _account_costs(account: SubscriptionScan, archive: dict) -> dict:
    previous = {scope: days for scope, days in archive.items() if scope.subscription_id == account.subscription_id}
    return _merge_daily(previous, account.costs or {})


def _account_cost_source(account: SubscriptionScan, scope: Scope, has_amounts: bool) -> str | None:
    if not has_amounts:
        return None
    if scope not in (account.costs or {}):
        return "Saved billing export"
    if account.billing_status in {"rate_limited", "denied", "unauthorized", "unavailable"}:
        return "Cached Azure billing"
    return "Azure reported billing"


def _deployment_candidates(accounts: list[SubscriptionScan], archive: dict, cached: dict, today: date,
                           chronos: ChronosCPU | None, estimated_resources: frozenset[str]) -> list[dict]:
    changes = []
    for account in accounts:
        if not account.deployment_changes:
            continue
        costs = _account_costs(account, archive)
        currencies = {scope.currency for scope in costs}
        budgets = _monthly_budgets(account.budgets or [], today)
        baselines = {}
        for change in account.deployment_changes:
            group = change["resource_group"].casefold()
            scope = Scope(account.subscription_id, group, "USD")
            if deployment_key(change) in estimated_resources:
                changes.append({**change, "scope_id": scope.item_id})
                continue
            cutoff = min(today, date.fromisoformat(change["changed_on"]))
            baseline_key = (scope, cutoff)
            if baseline_key not in baselines:
                before_change = {day: amount for day, amount in costs.get(scope, {}).items() if day < cutoff} if group else {}
                budget, budget_source = (_choose_budget(scope, currencies, budgets[group], cached, account.budgets is not None)
                                         if group else (None, None))
                forecast = project_group(scope, before_change, today, 30, budget, chronos,
                                         source_available=bool(before_change), prefer_chronos=True)
                baselines[baseline_key] = {
                    "as_of": today.isoformat(), "first_30_days": forecast["forecast"],
                    "month_end": forecast["month_end"], "model": forecast["model"],
                    "budget": float(budget) if budget is not None else None, "budget_source": budget_source,
                    "cost_data_through": forecast["cost_data_through"],
                }
            changes.append({**change, "scope_id": scope.item_id, "baseline": baselines[baseline_key]})
    return changes


def run_scan(today: date, period: int, *, estimated_resources: frozenset[str] = frozenset()) -> dict:
    accounts = scan_tenant(today)
    if all(account.groups is None for account in accounts):
        issues = [f"{account.name} · {issue}" for account in accounts for issue in account.issues
                  if issue.startswith("Resource groups")]
        details = " ".join(issues)
        raise ScanError(f"The Azure service principal could not read resource group inventory. {details}".strip())
    archive, settled = _saved_costs()
    settled_resources = {}
    verified_review_costs = {}
    export_issue = None
    try:
        export = read_actual_export(today)
        archive = _merge_daily(archive, export.observed)
        settled = _merge_daily(settled, export.settled)
        settled_resources = export.settled_resources
        verified_review_costs = {scope.item_id: amounts for scope, amounts in export.settled.items()}
    except (OSError, ValueError, InvalidOperation, AttributeError):
        export_issue = "The configured Azure Actual Cost CSV could not be read. Check the path, format and settled-through date."
    start = today - timedelta(days=MAX_HISTORY)
    subscription_ids = [account.subscription_id for account in accounts]
    billing_coverage = billing_store.coverage(subscription_ids, start, today)
    try:
        billing_store.write_csv(subscription_ids, start, today)
    except OSError:
        export_issue = export_issue or "The Azure billing CSV could not be replaced. Close it if it is open and run another scan."
    cached = _cached_budgets(today) if any(account.budgets is None for account in accounts) else {}
    chronos = None
    try:
        chronos = ChronosCPU(min(4, os.cpu_count() or 1), offline=True)
    except (RuntimeError, OSError, ValueError):
        pass
    rows = [row for account in accounts for row in _subscription_rows(account, archive, cached, today, period, chronos)]
    priority = {"projected_overrun": 0, "projected_near_budget": 1, "forecast_ready": 2}
    rows.sort(key=lambda row: (priority.get(row["status"], 3), row["resource_group"].casefold(), row["subscription"]))
    return {
        "period": period, "forecast_start": today, "forecast_end": today + timedelta(days=period - 1),
        "groups": sum(len(account.groups or []) for account in accounts), "chronos_available": chronos is not None,
        "azure_identity": "service_principal",
        "subscriptions": [{"name": account.name, "id": account.subscription_id,
                           "groups": len(account.groups) if account.groups is not None else None,
                           "issues": account.issues} for account in accounts],
        "rows": rows,
        "deployment_changes": _deployment_candidates(accounts, archive, cached, today, chronos, estimated_resources),
        "pilot_actuals": {scope.item_id: amounts for scope, amounts in settled.items() if scope.resource_group},
        "pilot_reported": {scope.item_id: amounts for account in accounts for scope, amounts in (account.costs or {}).items()},
        "pilot_resource_reported": {key: days for account in accounts for key, days in account.resource_costs.items()},
        "resource_billing_available": [account.subscription_id for account in accounts if account.billing_status == "collected"],
        "pilot_resource_settled": settled_resources,
        "warning_verified_costs": verified_review_costs,
        "billing_coverage": billing_coverage,
        "cost_export_issue": export_issue,
    }
