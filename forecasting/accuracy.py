"""Publish a rolling Azure cost backtest for the Forecast Accuracy dashboard."""

import argparse
import json
import os
from collections import defaultdict
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

from forecasting.azure_billing import BACKFILL_REPORT_PATH, ROOT, billing_store
from forecasting.backtest import BASELINE_METHODS, ForecastResult, baseline, metrics, score_forecasts, select_folds
from forecasting.budget_replay import replay_budgets
from forecasting.chronos import ChronosCPU
from forecasting.data import Dataset, Scope, day_range, load_dataset, write_json

BASELINE = BASELINE_METHODS[0]
CHRONOS = "Chronos-2"
TARGET_WAPE = 10
MIN_HISTORY = 90
MAX_CONTEXT = 120


def report_path(mode: str) -> Path:
    return ROOT / f"forecast_accuracy_{mode}.json"


def evaluation_dataset(dataset: Dataset, reported: dict, names: dict, before: date, *, covered: dict | None = None) -> Dataset:
    """Prefer the newer complete subscription/day bill where Azure reported costs."""
    charges = defaultdict(set)
    for scope, amounts in reported.items():
        charges[scope.subscription_id, scope.currency].update(day for day in amounts if day < before)
    for (subscription, _), days in charges.items():
        if days:
            first, latest = min(days), max(days)
            # Within the reported currency's lifespan, a successful query with no charge is a zero.
            month_end = (latest.replace(day=28) + timedelta(days=4)).replace(day=1)
            days.update(day for day in (covered or {}).get(subscription, ()) if first <= day < min(month_end, before))

    groups = {}
    subscriptions = defaultdict(lambda: defaultdict(Decimal))
    for scope in dataset.series.keys() | reported.keys():
        prior = {day: value for day, value in dataset.series.get(scope, {}).items() if day < before}
        recent = {day: value for day, value in reported.get(scope, {}).items() if day < before}
        if not prior and not recent:
            continue
        first = min(prior.keys() | recent.keys())
        reported_days = charges[scope.subscription_id, scope.currency]
        amounts = {**prior, **{day: recent.get(day, Decimal(0)) for day in reported_days if day >= first}}
        if scope.resource_group:
            groups[scope] = amounts
        parent = Scope(scope.subscription_id, "", scope.currency, subscription_total=True)
        for day, value in amounts.items():
            subscriptions[parent][day] += value
    return replace(dataset, series={**groups, **subscriptions}, subscription_names={**dataset.subscription_names, **names})


def score_30_day(results: list[ForecastResult]) -> float | None:
    return metrics(results, 30)["horizon_total_wape_pct"]


def by_scope_report(dataset: Dataset, results: list[ForecastResult], quality: list[dict]) -> tuple[list[dict], list[dict]]:
    index = defaultdict(lambda: defaultdict(list))
    for result in results:
        index[result.fold.scope][result.method].append(result)

    observed = {row["item_id"]: row for row in quality}
    by_segment = defaultdict(lambda: defaultdict(list))
    selected_by_segment = defaultdict(list)
    totals = defaultdict(int)
    scopes = []
    for scope in sorted(dataset.series, key=lambda item: item.item_id):
        segment = ("subscription" if scope.subscription_total else "resource_group", scope.currency)
        totals[segment] += 1
        methods = index.get(scope)
        actual_windows = {}
        validation = holdout = {}
        chosen = None
        if methods:
            validation = {method: score_30_day(rows[:-1]) for method, rows in methods.items()}
            holdout = {method: score_30_day(rows[-1:]) for method, rows in methods.items()}
            ranked = [method for method, score in validation.items() if score is not None]
            if ranked:
                chosen = min(ranked, key=lambda method: (validation[method], method != BASELINE))
            default = BASELINE if BASELINE in methods else next(iter(methods))
            selected_by_segment[segment].append(methods[chosen or default][-1])
            for method, rows in methods.items():
                by_segment[segment][method].append(rows[-1])
                for row in rows:
                    fold = row.fold
                    window = actual_windows.setdefault(fold.origin, {
                        "start": fold.target_dates[0].isoformat(), "end": fold.target_dates[-1].isoformat(),
                        "phase": row.phase, "actual": sum(fold.actual), "forecast": {},
                    })
                    window["forecast"][method] = sum(point.p50 for point in row.quantiles)
        scopes.append({
            "id": scope.item_id, "level": segment[0], "currency": scope.currency,
            "subscription": dataset.subscription_names[scope.subscription_id], "resource_group": scope.resource_group,
            "eligible_windows": observed[scope.item_id]["eligible_folds"], "windows": list(actual_windows.values()),
            "validation_pick": chosen, "holdout_wape": holdout,
        })
    segments = []
    for (level, currency), total in sorted(totals.items()):
        methods = by_segment[level, currency]
        segments.append({
            "level": level, "currency": currency, "scopes": total,
            "scored_scopes": len(next(iter(methods.values()), [])),
            "holdout_wape": {method: score_30_day(rows) for method, rows in methods.items()},
            "selection_wape": score_30_day(selected_by_segment[level, currency]) if methods else None,
        })
    return scopes, segments


def load_live_inputs(as_of: date) -> tuple[Dataset, dict[Scope, tuple[Decimal, str]], str | None, list[str]]:
    from backend.predictive_scans import store

    closed_month = as_of.replace(day=1)
    reported, names, covered = billing_store.observed_group_costs(closed_month) if billing_store.path.is_file() else ({}, {}, {})
    archived = Dataset({}, {}, 0, 0, [])
    sources = ["Azure Actual Cost sync"] if reported else []
    for coverage in sorted(ROOT.parent.glob("azure_cost_training_*_coverage.csv"), reverse=True):
        costs = coverage.with_name(coverage.name.removesuffix("_coverage.csv") + ".csv")
        if costs.is_file():
            archived = load_dataset(costs, coverage)
            sources.insert(0, "Categorized Azure billing export")
            break

    dataset = evaluation_dataset(archived, reported, names, closed_month, covered=covered)
    with store.state() as state:
        scan = state.get("last_scan") or {}
    rows = {row["id"]: row for row in scan.get("rows", []) if row.get("budget") and row.get("budget_source")}
    budgets = {scope: (Decimal(str(rows[scope.item_id]["budget"])), rows[scope.item_id]["budget_source"])
               for scope in dataset.series if scope.resource_group and scope.item_id in rows}
    return dataset, budgets, scan.get("forecast_start"), sources


def load_demo_inputs(as_of: date) -> tuple[Dataset, dict[Scope, tuple[Decimal, str]], str, list[str]]:
    end = as_of.replace(day=1)
    days = day_range(end - timedelta(days=210), 210)
    platform = Scope("demo", "demo-platform", "USD")
    operations = Scope("demo", "demo-devops", "USD")
    names = {"demo": "Sample Azure subscription"}
    reported = {
        platform: {day: Decimal(12 + position // 19 + (4 if day.isoweekday() <= 5 else 0))
                   for position, day in enumerate(days)},
        operations: {day: Decimal(6 + (4 if day.isoweekday() <= 5 else 0)) for day in days},
    }
    dataset = evaluation_dataset(Dataset({}, {}, 0, 0, []), reported, names, end)
    budgets = {platform: (Decimal(650), "Sample budget"), operations: (Decimal(500), "Sample budget")}
    return dataset, budgets, as_of.isoformat(), ["Synthetic Azure costs"]


def publish_report(path: Path, report: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        write_json(temporary, report)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def main() -> None:
    from backend.database import DATA_MODE

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folds", type=int, default=3, help="Number of 30-day windows")
    parser.add_argument("--as-of", type=date.fromisoformat, default=datetime.now(ZoneInfo("Africa/Lusaka")).date())
    parser.add_argument("--allow-model-download", action="store_true")
    args = parser.parse_args()
    if args.folds < 2:
        parser.error("Use at least two windows so the latest can serve as the holdout.")

    try:
        inputs = load_demo_inputs if DATA_MODE == "demo" else load_live_inputs
        dataset, budgets, budget_as_of, sources = inputs(args.as_of)
        if not dataset.series:
            raise ValueError("No Azure cost history is available from completed months.")
        last_day = max(max(amounts) for amounts in dataset.series.values())
        selected, quality = select_folds(dataset, last_day, args.folds, MIN_HISTORY, MAX_CONTEXT)
        if not selected:
            raise ValueError("No scope has all requested 30-day windows and enough contiguous training history.")
        chronos = ChronosCPU(min(4, os.cpu_count() or 1), offline=not args.allow_model_download)
        models = {CHRONOS: chronos.predict, BASELINE: lambda ctx, days: baseline(ctx.costs, days, BASELINE)}
        print(f"Backtesting {len(selected)} scopes through {last_day} across {args.folds} windows.", flush=True)
        results = score_forecasts(selected, list(selected), {
            method: (lambda ctx, predict=predict: predict(ctx, 30)) for method, predict in models.items()
        })
        scopes, segments = by_scope_report(dataset, results, quality)
        replay_limits = {scope: limit for scope, limit in budgets.items() if scope in selected}
        print(f"Replaying monthly budget warnings for {len(replay_limits)} scored resource groups.", flush=True)
        replay = replay_budgets(dataset, replay_limits, last_day, models, MIN_HISTORY, MAX_CONTEXT, args.folds)
        billing_history = None
        if DATA_MODE == "live" and BACKFILL_REPORT_PATH.is_file():
            billing_history = json.loads(BACKFILL_REPORT_PATH.read_text(encoding="utf-8"))
            if billing_history["through"] > last_day.isoformat():
                billing_history = None
        publish_report(report_path(DATA_MODE), {
            "mode": DATA_MODE, "generated_at": datetime.now(ZoneInfo("Africa/Lusaka")).isoformat(timespec="seconds"),
            "through": last_day.isoformat(), "window_count": args.folds, "min_history": MIN_HISTORY,
            "target_wape": TARGET_WAPE, "sources": sources, "chronos_revision": chronos.metadata["revision"],
            "scopes": scopes, "segments": segments, "budget_replay": {"as_of": budget_as_of, **replay},
            "billing_history": billing_history,
        })
    except (OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f"Forecast accuracy run failed: {exc}\n")
    print(f"Published {report_path(DATA_MODE)}", flush=True)


if __name__ == "__main__":
    main()
