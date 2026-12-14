"""Replay budget warnings with today's budget limits and historical costs."""

from datetime import date, timedelta
from decimal import Decimal
from itertools import accumulate
from math import isfinite

from forecasting.backtest import ForecastInput
from forecasting.data import Dataset, Scope, day_range

WARNING_DAYS = 7


def replay_budgets(dataset: Dataset, budgets: dict[Scope, tuple[Decimal, str]], last_day: date,
                   models: dict, min_history: int, max_context: int, months: int) -> dict:
    scores = {method: dict(evaluated=0, overruns=0, early=0, late=0, missed=0, false_alerts=0) for method in models}
    sources: set[str] = set()
    month_end = last_day
    if (last_day + timedelta(days=1)).month == last_day.month:
        month_end = last_day.replace(day=1) - timedelta(days=1)

    for _ in range(months):
        month_start = month_end.replace(day=1)
        targets = day_range(month_start, month_end.day)
        month_end = month_start - timedelta(days=1)
        for scope, (limit, source) in budgets.items():
            costs = dataset.series[scope]
            if any(day not in costs for day in targets):
                continue
            running = (Decimal(0), *accumulate(costs[day] for day in targets))
            crossing = next((day for day, spent in zip(targets, running[1:]) if spent >= limit), None)
            cutoffs = []
            for elapsed in range(0, len(targets), WARNING_DAYS):
                issue_date = targets[elapsed]
                if crossing is not None and crossing < issue_date:
                    break
                dates = []
                for offset in range(1, max_context + 1):
                    day = issue_date - timedelta(days=offset)
                    if day not in costs:
                        break
                    dates.append(day)
                if len(dates) >= min_history:
                    history = tuple(reversed(dates))
                    context = ForecastInput(scope.item_id, history, tuple(float(costs[day]) for day in history))
                    cutoffs.append((issue_date, running[elapsed], len(targets) - elapsed, context))
            if not cutoffs:
                continue
            sources.add(source)
            for method, predict in models.items():
                score = scores[method]
                score["evaluated"] += 1
                score["overruns"] += crossing is not None
                warning = None
                for issue_date, month_to_date, days_left, context in cutoffs:
                    forecast = predict(context, days_left)
                    if len(forecast) != days_left or any(not isfinite(point.p50) for point in forecast):
                        raise ValueError(f"{method} returned an invalid budget forecast")
                    if month_to_date + sum(Decimal(str(point.p50)) for point in forecast) >= limit:
                        warning = issue_date
                        break
                if crossing is None:
                    score["false_alerts"] += warning is not None
                elif warning is None:
                    score["missed"] += 1
                elif (crossing - warning).days >= WARNING_DAYS:
                    score["early"] += 1
                else:
                    score["late"] += 1
    return {"lead_days": WARNING_DAYS, "sources": sorted(sources), "methods": scores}
