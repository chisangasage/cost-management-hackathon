"""Evaluate competing methods on the same chronological Azure cost folds."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from math import isfinite
from statistics import fmean
from typing import Callable

from forecasting.data import Dataset, Scope, day_range

HORIZONS = (7, 30)
FORECAST_DAYS = max(HORIZONS)
MIN_INTERVAL_RESIDUALS = 14
BASELINE_METHODS = ("28-day mean", "same weekday")


@dataclass(frozen=True)
class Fold:
    scope: Scope
    origin: date
    history_dates: tuple[date, ...]
    history: tuple[float, ...]
    target_dates: tuple[date, ...]
    actual: tuple[float, ...]


@dataclass(frozen=True)
class ForecastInput:
    item_id: str
    dates: tuple[date, ...]
    costs: tuple[float, ...]


@dataclass(frozen=True)
class Quantiles:
    p10: float | None
    p50: float
    p90: float | None


@dataclass(frozen=True)
class ForecastResult:
    method: str
    fold: Fold
    phase: str
    quantiles: tuple[Quantiles, ...]


def select_folds(dataset: Dataset, last_day: date, fold_count: int, min_history: int, max_context: int):
    last_origin = last_day - timedelta(days=FORECAST_DAYS)
    origins = [
        last_origin - timedelta(days=offset * FORECAST_DAYS)
        for offset in reversed(range(fold_count))
    ]
    eligible = {}
    quality = []
    for scope, amounts in dataset.series.items():
        available = {day: value for day, value in amounts.items() if day <= last_day}
        folds = []
        for origin in origins:
            targets = day_range(origin + timedelta(days=1), FORECAST_DAYS)
            if any(day not in available for day in targets):
                continue
            context = []
            for offset in range(max_context):
                day = origin - timedelta(days=offset)
                if day not in available:
                    break
                context.append(day)
            if len(context) < min_history:
                continue
            history_days = tuple(reversed(context))
            folds.append(Fold(
                scope, origin, history_days, tuple(float(available[day]) for day in history_days),
                targets, tuple(float(available[day]) for day in targets),
            ))
        if available:
            first, last = min(available), max(available)
            gaps = (last - first).days + 1 - len(available)
            longest = streak = 0
            previous = None
            for day in sorted(available):
                streak = streak + 1 if previous and (day - previous).days == 1 else 1
                longest = max(longest, streak)
                previous = day
        else:
            first = last = None
            gaps = longest = 0
        quality.append({
            "item_id": scope.item_id,
            "subscription_id": scope.subscription_id,
            "subscription_name": dataset.subscription_names[scope.subscription_id],
            "resource_group": scope.resource_group,
            "currency": scope.currency,
            "observed_days": len(available),
            "first_observed_day": first.isoformat() if first else "",
            "last_observed_day": last.isoformat() if last else "",
            "missing_days_in_span": gaps,
            "longest_contiguous_days": longest,
            "eligible_folds": len(folds),
            "eligible_for_backtest": len(folds) == fold_count,
        })
        if len(folds) == fold_count:
            eligible[scope] = folds
    return eligible, quality


def pilot_scopes(eligible: dict[Scope, list[Fold]], max_scopes: int) -> list[Scope]:
    """Prefer long, continuous input histories and cover more than one subscription when feasible."""
    ranked = sorted(eligible, key=lambda scope: (
        -sum(len(fold.history) for fold in eligible[scope]), scope.item_id,
    ))
    preferred = {}
    for scope in ranked:
        preferred.setdefault(scope.subscription_id, scope)
    selected = list(preferred.values())
    selected.extend(scope for scope in ranked if scope not in preferred.values())
    return selected if max_scopes == 0 else selected[:max_scopes]


def percentile(values: list[float], probability: float) -> float:
    values = sorted(values)
    position = (len(values) - 1) * probability
    left = int(position)
    right = min(left + 1, len(values) - 1)
    return values[left] + (values[right] - values[left]) * (position - left)


def baseline(history: tuple[float, ...], horizon: int, method: str) -> tuple[Quantiles, ...]:
    if method == BASELINE_METHODS[0]:
        def point(stop: int, _: int) -> float:
            return fmean(history[stop - 28:stop])
    elif method == BASELINE_METHODS[1]:
        def point(stop: int, lead: int) -> float:
            return history[stop - 7 + ((lead - 1) % 7)]
    else:
        raise ValueError(f"Unknown baseline {method}")

    predictions = []
    for lead in range(1, horizon + 1):
        center = point(len(history), lead)
        residuals = [
            history[stop + lead - 1] - point(stop, lead)
            for stop in range(28, len(history) - lead + 1)
        ]
        lower = upper = None
        if len(residuals) >= MIN_INTERVAL_RESIDUALS:
            lower = min(center, center + percentile(residuals, 0.10))
            upper = max(center, center + percentile(residuals, 0.90))
        predictions.append(Quantiles(lower, center, upper))
    return tuple(predictions)


def score_forecasts(
    folds: dict[Scope, list[Fold]], selected: list[Scope],
    models: dict[str, Callable[[ForecastInput], tuple[Quantiles, ...]]],
) -> list[ForecastResult]:
    results = []
    for scope in selected:
        for index, fold in enumerate(folds[scope]):
            phase = "holdout" if index == len(folds[scope]) - 1 else "selection"
            context = ForecastInput(fold.scope.item_id, fold.history_dates, fold.history)
            for model, method in models.items():
                quantiles = method(context)
                if len(quantiles) != FORECAST_DAYS:
                    raise ValueError(f"{model} returned an unexpected number of days")
                for q in quantiles:
                    if not all(isfinite(value) for value in (q.p10, q.p50, q.p90) if value is not None):
                        raise ValueError(f"{model} returned a non-finite forecast")
                    if (q.p10 is None) != (q.p90 is None):
                        raise ValueError(f"{model} returned an incomplete interval")
                    if q.p10 is not None and not q.p10 <= q.p50 <= q.p90:
                        raise ValueError(f"{model} returned crossing quantiles")
                results.append(ForecastResult(model, fold, phase, quantiles))
    return results


def metrics(results: list[ForecastResult], horizon: int) -> dict:
    actual, errors, covered = [], [], []
    total_actual, total_errors = [], []
    for result in results:
        rows = list(zip(result.fold.actual[:horizon], result.quantiles[:horizon]))
        actual.extend(value for value, _ in rows)
        errors.extend(q.p50 - value for value, q in rows)
        covered.extend(q.p10 <= value <= q.p90 for value, q in rows if q.p10 is not None)
        period = sum(value for value, _ in rows)
        total_actual.append(period)
        total_errors.append(sum(q.p50 for _, q in rows) - period)
    abs_error = sum(abs(value) for value in errors)
    denom = sum(abs(value) for value in actual)
    total_denom = sum(abs(value) for value in total_actual)
    return {
        "folds": len(results),
        "scored_days": len(actual),
        "wape_pct": 100 * abs_error / denom if denom else None,
        "mae": abs_error / len(errors),
        "bias": sum(errors) / len(errors),
        "p10_p90_coverage_pct": 100 * sum(covered) / len(covered) if covered else None,
        "interval_days": len(covered),
        "horizon_total_wape_pct": 100 * sum(abs(value) for value in total_errors) / total_denom if total_denom else None,
    }


def compare(results: list[ForecastResult]) -> tuple[list[dict], list[dict]]:
    by_item = defaultdict(list)
    for result in results:
        by_item[result.fold.scope.item_id].append(result)
    comparison, selections = [], []
    for item_id, item in by_item.items():
        for horizon in HORIZONS:
            by_model_phase = defaultdict(list)
            for result in item:
                by_model_phase[result.method, result.phase].append(result)
            scores = {key: metrics(rows, horizon) for key, rows in by_model_phase.items()}
            for (model, phase), score in scores.items():
                comparison.append({
                    "item_id": item_id, "horizon_days": horizon, "method": model,
                    "phase": phase, **score,
                })
            options = {
                model: score for (model, phase), score in scores.items() if phase == "selection"
            }
            measure = "mae" if next(iter(options.values()))["wape_pct"] is None else "wape_pct"
            # The final fold is untouched by the choice, and ties favor the cheaper baseline.
            chosen = min(options, key=lambda method: (options[method][measure], method not in BASELINE_METHODS, method))
            holdout = scores[chosen, "holdout"]
            selections.append({
                "item_id": item_id, "horizon_days": horizon, "selected_method": chosen,
                "selection_metric": measure, "selection_score": options[chosen][measure],
                **{f"holdout_{key}": value for key, value in holdout.items()},
                "passes_30_day_wape_target": holdout["wape_pct"] <= 15
                if horizon == 30 and holdout["wape_pct"] is not None else None,
            })
    return comparison, selections
