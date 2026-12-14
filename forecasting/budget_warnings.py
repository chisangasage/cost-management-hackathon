"""Project month-end cost against approved Azure resource group budgets."""

import argparse
import json
import os
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from math import isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Callable

from backend.budget_warning_report import MAX_BUDGET_AGE, MAX_COST_AGE, PROJECTED_NEAR_BUDGET_RATIO, REPORT_PATH
from forecasting.backtest import BASELINE_METHODS, FORECAST_DAYS, ForecastInput, Quantiles, baseline
from forecasting.data import Dataset, Scope, day_range, file_hash, load_dataset, read_csv

@dataclass(frozen=True)
class ApprovedBudget:
    scope: Scope
    name: str
    amount: Decimal
    synced_on: date


@dataclass(frozen=True)
class ModelChoice:
    method: str
    heldout_wape: float


def approved_budgets(db) -> list[ApprovedBudget]:
    from sqlalchemy import select
    from backend.models import Provider, ScopedBudget, Subscription

    rows = db.execute(
        select(ScopedBudget, Subscription.external_account_id)
        .join(Subscription, Subscription.id == ScopedBudget.subscription_id)
        .join(Provider, Provider.id == ScopedBudget.provider_id)
        .where(Provider.name == "Azure", ScopedBudget.source == "Azure",
               ScopedBudget.scope_type == "resource_group", ScopedBudget.monthly_limit > 0)
    )
    output = {}
    for budget, subscription_id in rows:
        if subscription_id and budget.scope_key:
            scope = Scope(subscription_id.lower(), budget.scope_key.strip().casefold(), budget.currency.upper())
            candidate = ApprovedBudget(scope, budget.name, budget.monthly_limit, budget.refreshed_at.date())
            current = output.get(scope)
            if current is None or (candidate.amount, -candidate.synced_on.toordinal()) < (current.amount, -current.synced_on.toordinal()):
                output[scope] = candidate
    return list(output.values())


def read_model_choices(directory: Path, costs: Path, coverage: Path) -> tuple[dict[str, ModelChoice], dict]:
    dataset_dir = directory.parent
    dataset_manifest = json.loads((dataset_dir / "dataset_manifest.json").read_text(encoding="utf-8"))
    manifest = json.loads((directory / "backtest_manifest.json").read_text(encoding="utf-8"))
    if (
        dataset_manifest["cost_source_sha256"] != file_hash(costs)
        or dataset_manifest["coverage_source_sha256"] != file_hash(coverage)
        or manifest["daily_dataset_sha256"] != file_hash(dataset_dir / "daily_costs_model.csv")
    ):
        raise ValueError("The selected models belong to a different cost or coverage export. Rerun the backtest.")
    usable = {}
    fields = {"item_id", "horizon_days", "selected_method", "passes_30_day_wape_target", "holdout_wape_pct"}
    for item in read_csv(directory / "model_selection.csv", fields):
        if item["horizon_days"] == "30" and item["passes_30_day_wape_target"] == "True":
            error = float(item["holdout_wape_pct"])
            if isfinite(error) and 0 <= error <= 15 and item["selected_method"] in manifest["methods"]:
                usable[item["item_id"]] = ModelChoice(item["selected_method"], error)
    return usable, manifest


def assess_budget(
    budget: ApprovedBudget, choice: ModelChoice, dataset: Dataset, as_of: date, min_history: int,
    max_context: int, predict: Callable[[ForecastInput], tuple[Quantiles, ...]],
) -> dict:
    scope = budget.scope
    start = as_of.replace(day=1)
    end = (start.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    provisional = dataset.provisional_series.get(scope, {})
    amounts = {
        day: amount for day, amount in
        {**dataset.series.get(scope, {}), **provisional}.items()
        if day < as_of
    }
    origin = max(amounts, default=None)
    output = {
        "id": f"{scope.item_id}|{start:%Y-%m}",
        "subscription_id": scope.subscription_id,
        "subscription_name": dataset.subscription_names.get(scope.subscription_id, scope.subscription_id),
        "resource_group": scope.resource_group, "currency": scope.currency,
        "budget_name": budget.name, "budget": float(budget.amount), "budget_synced_on": budget.synced_on.isoformat(),
        "model": choice.method, "holdout_wape_pct": round(choice.heldout_wape, 2),
        "cost_data_through": origin.isoformat() if origin else None,
        "period_end": end.isoformat(), "billing_provisional": False,
        "reported_spend": None, "projected_spend": None, "overrun": None, "crossing_date": None,
        "status": "insufficient_data", "reason": None,
    }
    if abs((as_of - budget.synced_on).days) > MAX_BUDGET_AGE:
        return {**output, "status": "stale_budget", "reason": "Refresh the Azure budget before evaluating this scope."}
    if origin is None:
        return {**output, "reason": "The Azure export has no observed costs for this scope."}
    if (as_of - origin).days > MAX_COST_AGE:
        return {**output, "status": "stale_costs", "reason": "The latest observed cost is more than two days old."}
    month_days = day_range(start, max(0, (origin - start).days + 1))
    if any(day not in amounts for day in month_days):
        return {**output, "reason": "The current month contains unobserved cost days."}
    actual = sum((amounts[day] for day in month_days), Decimal(0))
    spent_ratio = actual / budget.amount
    actual_status = (
        "budget_reached" if spent_ratio >= 1 else
        "near_budget" if spent_ratio >= Decimal("0.85") else
        "watch" if spent_ratio >= Decimal("0.70") else "insufficient_data"
    )
    output.update({
        "reported_spend": float(actual), "status": actual_status,
        "billing_provisional": any(day in provisional for day in month_days),
    })
    if spent_ratio >= 1:
        cumulative = Decimal(0)
        for day in month_days:
            cumulative += amounts[day]
            if cumulative >= budget.amount:
                output["crossing_date"] = day.isoformat()
                break
    context_days = []
    for offset in range(max_context):
        day = origin - timedelta(days=offset)
        if day not in amounts:
            break
        context_days.append(day)
    days_left = (end - origin).days
    if len(context_days) < min_history or days_left > FORECAST_DAYS:
        return {**output, "reason": "The available history or remaining period is outside the tested forecast limits."}

    dates = tuple(reversed(context_days))
    context = ForecastInput(scope.item_id, dates, tuple(float(amounts[day]) for day in dates))
    prediction = predict(context)
    if len(prediction) != FORECAST_DAYS or any(not isfinite(point.p50) for point in prediction):
        raise ValueError("The selected method did not return a complete finite forecast")
    running = actual
    for day, point in zip(day_range(origin + timedelta(days=1), days_left), prediction):
        running += Decimal(str(point.p50))
        if running >= budget.amount and output["crossing_date"] is None:
            output["crossing_date"] = day.isoformat()
    if spent_ratio >= 1:
        status = actual_status
    elif output["crossing_date"] is not None:
        status = "projected_overrun"
    elif running >= budget.amount * PROJECTED_NEAR_BUDGET_RATIO:
        status = "projected_near_budget"
    else:
        status = "within_budget" if actual_status == "insufficient_data" else actual_status
    output.update({
        "projected_spend": float(running),
        "overrun": float(max(Decimal(0), running - budget.amount)), "status": status,
    })
    return output


def add_spend_drivers(rows: list[dict], source: Path, month_start: date):
    active = {row["id"]: row for row in rows if row["reported_spend"] is not None}
    totals = defaultdict(lambda: defaultdict(Decimal))
    for line in read_csv(source, {"subscription_id", "resource_group", "currency", "usage_date",
                                  "service_name", "cost_category", "actual_cost_pretax"}):
        scope = Scope(line["subscription_id"].strip().lower(), line["resource_group"].strip().casefold(),
                      line["currency"].strip().upper())
        key = f"{scope.item_id}|{month_start:%Y-%m}"
        if key in active and month_start.isoformat() <= line["usage_date"] <= active[key]["cost_data_through"]:
            totals[key][line["service_name"] or line["cost_category"] or "Unassigned service"] += Decimal(line["actual_cost_pretax"])
    for row in rows:
        ordered = sorted(totals[row["id"]].items(), key=lambda entry: (-entry[1], entry[0]))
        row["top_services"] = [{"service": label, "cost": float(value)} for label, value in ordered[:3] if value > 0]


def main():
    from backend.database import DATA_MODE, SessionLocal

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--costs", type=Path, required=True)
    parser.add_argument("--coverage", type=Path, required=True)
    parser.add_argument("--backtest-dir", type=Path, default=Path("data/forecasting/backtest"))
    parser.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    parser.add_argument("--output", type=Path, default=REPORT_PATH)
    args = parser.parse_args()
    if DATA_MODE != "live":
        parser.error("Use the live workspace profile for approved Azure budgets")
    try:
        choices, manifest = read_model_choices(args.backtest_dir, args.costs, args.coverage)
        if args.as_of <= date.fromisoformat(manifest["last_test_day"]):
            raise ValueError("Budget warnings require a date after the backtest holdout")
        dataset = load_dataset(args.costs, args.coverage)
        with SessionLocal() as db:
            budgets = approved_budgets(db)
        rows = []
        chronos = None
        for budget in budgets:
            choice = choices.get(budget.scope.item_id)
            if choice is None:
                continue
            if choice.method == "Chronos-2":
                from forecasting.chronos import ChronosCPU, MODEL_REVISION
                if (manifest.get("chronos") or {}).get("revision") != MODEL_REVISION:
                    raise ValueError("The cached Chronos-2 revision differs from the backtest")
                if chronos is None:
                    chronos = ChronosCPU(min(4, os.cpu_count() or 1), offline=True)
                predict = chronos
            elif choice.method in BASELINE_METHODS:
                def predict(context, method=choice.method):
                    return baseline(context.costs, FORECAST_DAYS, method)
            else:
                raise ValueError(f"Unsupported method: {choice.method}")
            rows.append(assess_budget(budget, choice, dataset, args.as_of, manifest["minimum_contiguous_history_days"],
                                      manifest["max_context_days"], predict))
        add_spend_drivers(rows, args.costs, args.as_of.replace(day=1))
        priority = {"budget_reached": 0, "projected_overrun": 1, "near_budget": 2, "projected_near_budget": 3, "watch": 4}
        rows.sort(key=lambda row: (priority.get(row["status"], len(priority)), -(row["overrun"] or 0), row["resource_group"]))
        report = {
            "as_of": args.as_of.isoformat(), "backtest_through": manifest["last_test_day"],
            "approved_budgets": len(budgets), "qualified_budgets": len(rows), "rows": rows,
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", encoding="utf-8", dir=args.output.parent, delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(report, handle, indent=2, allow_nan=False)
            handle.write("\n")
        temporary.replace(args.output)
        print(json.dumps({"approved_budgets": len(budgets), "qualified_budgets": len(rows),
                          "warnings": sum(row["status"] in priority for row in rows), "report": str(args.output)}))
    except (KeyError, OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f"Budget warning generation failed: {exc}\n")


if __name__ == "__main__":
    main()
