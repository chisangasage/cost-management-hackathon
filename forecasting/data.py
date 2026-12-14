"""Create observed daily actual costs from the Azure training and coverage exports."""

import csv
import hashlib
import json
import re
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import quote

COST_BASIS = "actual_pretax"
DATASET_FIELDS = ("item_id", "timestamp", "daily_cost")
SOURCE_FIELDS = {
    "usage_date", "subscription_id", "subscription_name", "resource_group",
    "resource_id", "service_name", "currency", "actual_cost_pretax", "billing_status",
}
COVERAGE_FIELDS = {"subscription_id", "window_start", "window_end", "status", "row_count"}


@dataclass(frozen=True)
class Scope:
    subscription_id: str
    resource_group: str
    currency: str
    subscription_total: bool = False

    @property
    def item_id(self) -> str:
        group = f"group:{quote(self.resource_group, safe='')}" if self.resource_group else "unallocated"
        if self.subscription_total:
            group = "subscription"
        return "|".join((self.subscription_id, group, self.currency, COST_BASIS))


@dataclass(frozen=True)
class Window:
    subscription_id: str
    start: date
    end: date
    status: str
    row_count: int


@dataclass
class Dataset:
    series: dict[Scope, dict[date, Decimal]]
    subscription_names: dict[str, str]
    source_rows: int
    provisional_rows: int
    windows: list[Window]
    provisional_series: dict[Scope, dict[date, Decimal]] = field(default_factory=dict)


def read_csv(path: Path, required: set[str]):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = required - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"{path.name} is missing columns: {', '.join(sorted(missing))}")
        for number, row in enumerate(reader, 2):
            if None in row or any(row.get(field) is None for field in required):
                raise ValueError(f"{path.name} has an invalid CSV row at line {number}")
            yield row


def day_range(first: date, count: int) -> tuple[date, ...]:
    return tuple(first + timedelta(days=offset) for offset in range(count))


def load_dataset(cost_path: Path, coverage_path: Path) -> Dataset:
    coverage: dict[str, list[Window]] = defaultdict(list)
    for row in read_csv(coverage_path, COVERAGE_FIELDS):
        window = Window(
            row["subscription_id"].strip().lower(), date.fromisoformat(row["window_start"]),
            date.fromisoformat(row["window_end"]), row["status"], int(row["row_count"]),
        )
        if not window.subscription_id or window.end < window.start or window.row_count < 0:
            raise ValueError("The coverage export has an invalid subscription or window")
        if (window.row_count > 0) != (window.status == "rows_returned"):
            raise ValueError("Coverage row count conflicts with its status")
        coverage[window.subscription_id].append(window)

    starts = {}
    for subscription_id, windows in coverage.items():
        windows.sort(key=lambda window: window.start)
        if any(right.start <= left.end for left, right in zip(windows, windows[1:])):
            raise ValueError(f"Overlapping coverage windows for subscription {subscription_id}")
        starts[subscription_id] = [window.start for window in windows]

    series: dict[Scope, dict[date, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    provisional_series: dict[Scope, dict[date, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    names = {}
    seen = set()
    observed = defaultdict(int)
    source_totals = defaultdict(Decimal)
    source_rows = provisional = 0

    for row in read_csv(cost_path, SOURCE_FIELDS):
        source_rows += 1
        subscription_id = row["subscription_id"].strip().lower()
        day = date.fromisoformat(row["usage_date"])
        currency = row["currency"].strip().upper()
        if not re.fullmatch(r"[A-Z]{3}", currency):
            raise ValueError(f"Invalid currency on {day}")
        try:
            amount = Decimal(row["actual_cost_pretax"])
        except InvalidOperation as exc:
            raise ValueError(f"Invalid cost on {day}") from exc
        if not amount.is_finite():
            raise ValueError(f"Invalid cost on {day}")

        index = bisect_right(starts.get(subscription_id, []), day) - 1
        if index < 0:
            raise ValueError(f"A billing row on {day} has no coverage window")
        window = coverage[subscription_id][index]
        if day > window.end or window.status != "rows_returned":
            raise ValueError(f"A billing row on {day} conflicts with its coverage window")
        observed[window] += 1

        key = (subscription_id, day, row["resource_id"].strip().casefold(), row["service_name"].strip(), currency)
        if key in seen:
            raise ValueError(f"Duplicate billing aggregate on {day} for subscription {subscription_id}")
        seen.add(key)
        names[subscription_id] = row["subscription_name"]
        scope = Scope(subscription_id, row["resource_group"].strip().casefold(), currency)
        if row["billing_status"] == "open_month_provisional":
            provisional += 1
            provisional_series[scope][day] += amount
            continue
        if row["billing_status"] != "historical":
            raise ValueError(f"Unknown billing status on {day}")

        source_totals[subscription_id, day, currency] += amount
        series[scope][day] += amount

    windows = [window for items in coverage.values() for window in items]
    for window in windows:
        if observed[window] != window.row_count:
            raise ValueError(
                f"Coverage count differs for {window.subscription_id} from {window.start}: "
                f"expected {window.row_count}, read {observed[window]}"
            )
    if not series:
        raise ValueError("The export has no historical cost rows")
    aggregated_totals = defaultdict(Decimal)
    for scope, amounts in series.items():
        for day, amount in amounts.items():
            aggregated_totals[scope.subscription_id, day, scope.currency] += amount
    if any(abs(aggregated_totals[key] - amount) >= Decimal("0.005") for key, amount in source_totals.items()):
        raise ValueError("Daily totals did not reconcile to the historical source rows")

    return Dataset(dict(series), names, source_rows, provisional, windows, dict(provisional_series))


def write_csv(path: Path, fields, rows):
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def write_json(path: Path, value: dict):
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def file_hash(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def write_dataset(dataset: Dataset, path: Path, cost_path: Path, coverage_path: Path):
    path.mkdir(parents=True, exist_ok=True)
    by_scope = sorted(dataset.series.items(), key=lambda entry: entry[0].item_id)
    write_csv(path / "daily_costs_model.csv", DATASET_FIELDS, (
        {"item_id": scope.item_id, "timestamp": day.isoformat(), "daily_cost": str(amount)}
        for scope, series in by_scope for day, amount in sorted(series.items())
    ))
    write_json(path / "dataset_manifest.json", {
        "cost_source": cost_path.name,
        "cost_source_sha256": file_hash(cost_path),
        "coverage_source": coverage_path.name,
        "coverage_source_sha256": file_hash(coverage_path),
        "cost_basis": COST_BASIS,
        "source_rows": dataset.source_rows,
        "historical_source_rows": dataset.source_rows - dataset.provisional_rows,
        "provisional_rows_excluded": dataset.provisional_rows,
        "daily_rows": sum(len(series) for _, series in by_scope),
        "scopes": len(by_scope),
        "latest_historical_day": max(max(series) for _, series in by_scope).isoformat(),
        "coverage_windows": len(dataset.windows),
        "coverage_issues": [
            {"subscription_id": w.subscription_id, "start": w.start.isoformat(),
             "end": w.end.isoformat(), "status": w.status}
            for w in dataset.windows if w.status != "rows_returned"
        ],
        "validation": "Unique source billing keys, coverage row counts and subscription/day/currency reconciliation",
        "missing_days": "Omitted. An explicit source charge totaling zero is preserved.",
    })
