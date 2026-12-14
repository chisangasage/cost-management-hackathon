"""Prepare Azure cost history and produce a reusable backtest report."""

import argparse
import os
from datetime import date
from functools import partial
from itertools import chain
from pathlib import Path
from time import perf_counter

from forecasting.backtest import (
    BASELINE_METHODS, FORECAST_DAYS, ForecastInput, baseline, compare,
    pilot_scopes, score_forecasts, select_folds,
)
from forecasting.data import file_hash, load_dataset, write_csv, write_dataset, write_json


def baseline_method(context: ForecastInput, name: str):
    return baseline(context.costs, FORECAST_DAYS, name)


def point_rows(results):
    for result in results:
        fold = result.fold
        for lead, (target, actual, q) in enumerate(zip(fold.target_dates, fold.actual, result.quantiles), 1):
            yield {
                "item_id": fold.scope.item_id, "method": result.method, "phase": result.phase,
                "origin": fold.origin.isoformat(), "target_date": target.isoformat(),
                "history_start": fold.history_dates[0].isoformat(), "history_days": len(fold.history),
                "lead_day": lead, "actual": actual, "p10": q.p10, "p50": q.p50, "p90": q.p90,
            }


def write_report(path, quality, comparisons, selections, results, metadata):
    path.mkdir(parents=True, exist_ok=True)
    write_csv(path / "scope_coverage.csv", quality[0].keys(), quality)
    write_csv(path / "backtest_metrics.csv", comparisons[0].keys(), comparisons)
    write_csv(path / "model_selection.csv", selections[0].keys(), selections)
    points = point_rows(results)
    first = next(points)
    write_csv(path / "backtest_predictions.csv", first.keys(), chain((first,), points))
    write_json(path / "backtest_manifest.json", metadata)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--costs", type=Path, required=True, help="Categorized daily Azure cost export")
    parser.add_argument("--coverage", type=Path, required=True, help="Coverage CSV from the same export")
    parser.add_argument("--output-dir", type=Path, default=Path("data/forecasting"))
    parser.add_argument("--prepare-only", action="store_true", help="Prepare and reconcile daily costs, then stop")
    parser.add_argument("--baselines-only", action="store_true", help="Skip loading Chronos-2")
    parser.add_argument("--offline", action="store_true", help="Load the pinned Chronos-2 revision from cache")
    parser.add_argument("--last-day", type=date.fromisoformat, help="Last permissible historical testing date")
    parser.add_argument("--folds", type=int, default=3, help="Number of 30-day rolling windows")
    parser.add_argument("--min-history", type=int, default=90, help="Minimum consecutive input cost days per fold")
    parser.add_argument("--max-context", type=int, default=365)
    parser.add_argument("--max-scopes", type=int, default=4, help="Use 0 to score all eligible scopes")
    parser.add_argument("--threads", type=int, default=min(4, os.cpu_count() or 1))
    args = parser.parse_args(argv)
    if args.folds < 2 or args.min_history < 28 or args.max_context < args.min_history:
        parser.error("Require at least two folds and a context limit at or above the minimum history of at least 28 days")
    if args.threads < 1 or args.max_scopes < 0:
        parser.error("Threads must be positive and max scopes must be nonnegative")

    started = perf_counter()
    try:
        dataset = load_dataset(args.costs, args.coverage)
        write_dataset(dataset, args.output_dir, args.costs, args.coverage)
        print(f"Prepared {sum(map(len, dataset.series.values())):,} daily rows across {len(dataset.series)} scopes.", flush=True)
        if args.prepare_only:
            return
        latest = max(max(series) for series in dataset.series.values())
        last_day = args.last_day or latest
        if last_day > latest:
            raise ValueError(f"The evaluation end cannot extend beyond historical data ({latest})")
        eligible, quality = select_folds(dataset, last_day, args.folds, args.min_history, args.max_context)
        chosen = pilot_scopes(eligible, args.max_scopes)
        if not chosen:
            raise ValueError("No scope has complete input and target days for the requested backtest")
        selected_ids = {scope.item_id for scope in chosen}
        for row in quality:
            row["selected_for_backtest"] = row["item_id"] in selected_ids
        print(f"Evaluating {len(chosen)} of {len(eligible)} eligible scopes through {last_day}.", flush=True)
        models = {name: partial(baseline_method, name=name) for name in BASELINE_METHODS}
        chronos_info = None
        if not args.baselines_only:
            from forecasting.chronos import ChronosCPU
            chronos = ChronosCPU(args.threads, args.offline)
            models["Chronos-2"] = chronos
            chronos_info = chronos.metadata
        results = score_forecasts(eligible, chosen, models)
        comparison, selections = compare(results)
        report_dir = args.output_dir / ("baseline_backtest" if args.baselines_only else "backtest")
        write_report(report_dir, quality, comparison, selections, results, {
            "daily_dataset_sha256": file_hash(args.output_dir / "daily_costs_model.csv"),
            "last_test_day": last_day.isoformat(), "eligible_scopes": len(eligible),
            "selected_scopes": len(chosen), "fold_count": args.folds, "horizons_days": [7, 30],
            "minimum_contiguous_history_days": args.min_history, "max_context_days": args.max_context,
            "methods": list(models), "chronos": chronos_info, "runtime_seconds": round(perf_counter() - started, 3),
            "split": "Nonoverlapping 30-day targets. Earlier folds select the method. Latest fold reports holdout performance.",
            "wape": "Daily absolute error divided by absolute daily actuals. Undefined when all actuals are zero.",
            "bias": "Mean forecast minus actual. Positive means overprediction.",
            "horizon_total_wape": "WAPE on whole-horizon summed p50 and actual per fold. No aggregate quantile interval.",
            "interval_target": "80% between daily p10 and p90. Baseline intervals use historical residuals at the same lead.",
        })
    except (OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f"Forecasting job failed: {exc}\n")
    print(f"Backtest results saved to {report_dir}.", flush=True)


if __name__ == "__main__":
    main()
