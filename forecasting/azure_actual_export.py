"""Load a locally synced Azure Actual Cost export for pilot reconciliation."""

import csv
import os
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import UUID

from forecasting.data import Scope


@dataclass(frozen=True)
class ActualCostExport:
    observed: dict
    settled: dict
    settled_resources: dict


def read_actual_export(today: date) -> ActualCostExport:
    filename = os.getenv("ZIG_AZURE_ACTUAL_COST_CSV")
    if not filename:
        return ActualCostExport({}, {}, {})
    settled_until = os.getenv("ZIG_AZURE_SETTLED_THROUGH")
    cutoff = date.fromisoformat(settled_until) if settled_until else None
    totals = defaultdict(lambda: defaultdict(Decimal))
    resources = defaultdict(lambda: defaultdict(Decimal))
    covered_days = defaultdict(set)
    with Path(filename).open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fields = {field.casefold(): field for field in reader.fieldnames or []}
        names = [next((fields[name] for name in alternatives if name in fields), None) for alternatives in (
            ("subscriptionid",), ("resourcegroup", "resourcegroupname"), ("date", "usagedate"),
            ("costinbillingcurrency", "pretaxcost"), ("billingcurrency", "billingcurrencycode", "currency"),
        )]
        if not all(names):
            raise ValueError("Expected Azure Actual Cost CSV columns")
        subscription_col, group_col, date_col, cost_col, currency_col = names
        resource_col = fields.get("resourceid")
        for row in reader:
            if not row[subscription_col]:
                continue
            sub = str(UUID(row[subscription_col].strip()))
            raw_day = row[date_col].strip()[:10]
            day = datetime.strptime(raw_day, "%m/%d/%Y").date() if "/" in raw_day else date.fromisoformat(raw_day)
            amount = Decimal(row[cost_col].strip())
            currency = row[currency_col].strip().upper()
            if not currency or not amount.is_finite():
                raise ValueError("Invalid Azure billing amount or currency")
            if day >= today:
                continue
            covered_days[sub, currency].add(day)
            group = row[group_col].strip().casefold()
            if group:
                totals[Scope(sub, group, currency)][day] += amount
            resource = (row.get(resource_col) or "").strip().casefold() if resource_col else ""
            if resource.startswith(f"/subscriptions/{sub}/"):
                resources[resource, currency, sub][day] += amount

    observed = {scope: {day: days.get(day, Decimal(0)) for day in covered_days[scope.subscription_id, scope.currency]}
                for scope, days in totals.items()}
    settled = {scope: {day: value for day, value in days.items() if cutoff is not None and day <= cutoff}
               for scope, days in observed.items()}
    settled_resources = {
        (resource, currency): {day: amounts.get(day, Decimal(0)) for day in covered_days[sub, currency]
                               if cutoff is not None and day <= cutoff}
        for (resource, currency, sub), amounts in resources.items()
    }
    return ActualCostExport(observed, settled, settled_resources)


def actual_export(today: date) -> tuple[dict, dict]:
    export = read_actual_export(today)
    return export.observed, export.settled
