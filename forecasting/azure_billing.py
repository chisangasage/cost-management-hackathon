"""Collect and persist Azure-reported daily actual costs across the tenant."""

import argparse
import csv
import json
import sqlite3
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx
from sqlalchemy import text

from backend.connectors.azure_costs import AzureCostConnector
from backend.connectors.azure_identity import AzureIdentityError, list_azure_subscriptions
from backend.database import engine
from backend.operational import data_directory
from forecasting.data import Scope

ROOT = data_directory() / "forecasting"
BACKFILL_REPORT_PATH = ROOT / "azure_billing_backfill.json"
LOOKBACK_DAYS = 120
OVERLAP_DAYS = 7
FAILED_RETRY_SECONDS = 3 * 60 * 60


@dataclass(frozen=True)
class DailyCost:
    day: date
    group: str
    resource_id: str
    currency: str
    amount: Decimal


def normalize_billing(subscription: str, pages: list[dict], start: date, end: date) -> list[DailyCost]:
    totals = defaultdict(Decimal)
    for page in pages:
        properties = page.get("properties", {})
        if not properties.get("rows"):
            continue
        columns = {item["name"].casefold(): i for i, item in enumerate(properties["columns"])}
        amount_col = next((columns[name] for name in ("pretaxcost", "cost", "costinbillingcurrency", "totalcost") if name in columns), None)
        group_col = next((columns[name] for name in ("resourcegroupname", "resourcegroup") if name in columns), None)
        currency_col = next((columns[name] for name in ("currency", "billingcurrencycode", "billingcurrency") if name in columns), None)
        if amount_col is None or group_col is None or currency_col is None or "usagedate" not in columns:
            raise ValueError("Azure did not return daily resource group costs.")
        resource_col = columns.get("resourceid")
        for row in properties["rows"]:
            day = date.fromisoformat(str(row[columns["usagedate"]])[:10])
            if not start <= day < end:
                continue
            currency = str(row[currency_col] or "").strip().upper()
            amount = Decimal(str(row[amount_col]))
            if len(currency) != 3 or not currency.isalpha() or not amount.is_finite():
                raise ValueError("Azure returned an invalid cost or currency.")
            group = str(row[group_col] or "").strip().casefold()
            resource = str(row[resource_col] or "").strip().casefold() if resource_col is not None else ""
            if resource and not resource.startswith(f"/subscriptions/{subscription}/"):
                resource = ""
            totals[day, group, resource, currency] += amount
    return [DailyCost(*key, amount) for key, amount in sorted(totals.items())]


class BillingStore:
    def __init__(self, path: Path):
        self.path = path

    def available(self) -> bool:
        return self.path.is_file()

    @contextmanager
    def connect(self, *, write: bool = False, snapshot: bool = False):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=15)) as conn, conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS daily_costs (
                subscription TEXT, day TEXT, group_name TEXT, resource_id TEXT, currency TEXT, amount TEXT,
                PRIMARY KEY(subscription, day, group_name, resource_id, currency))""")
            conn.execute("""CREATE TABLE IF NOT EXISTS refresh (
                subscription TEXT PRIMARY KEY, name TEXT, status TEXT, attempted REAL,
                from_day TEXT, to_day TEXT, success_end TEXT, initialized_start TEXT)""")
            conn.execute("""CREATE TABLE IF NOT EXISTS queried_days (
                subscription TEXT, day TEXT, PRIMARY KEY(subscription, day))""")
            conn.execute("""CREATE TABLE IF NOT EXISTS historical_queries (
                subscription TEXT, name TEXT, from_day TEXT, to_day TEXT, status TEXT, row_count INTEGER,
                PRIMARY KEY(subscription, from_day, to_day))""")
            if write or snapshot:
                conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn

    def previous(self, subscription: str) -> dict:
        with self.connect() as conn:
            return self.refresh_metadata(conn, subscription)

    @staticmethod
    def refresh_metadata(conn, subscription: str) -> dict:
        columns = ("name", "status", "attempted", "from_day", "to_day", "success_end", "initialized_start")
        row = conn.execute(f"SELECT {', '.join(columns)} FROM refresh WHERE subscription = ?", (subscription,)).fetchone()
        return dict(zip(columns, row)) if row else {}

    def record(self, subscription: str, name: str, start: date, end: date, attempted: float,
               status: str, rows: list[DailyCost] | None):
        with self.connect(write=True) as conn:
            previous = conn.execute("SELECT attempted, success_end, initialized_start FROM refresh WHERE subscription = ?",
                                    (subscription,)).fetchone()
            if previous and previous[0] > attempted:
                return
            successful_end = previous[1] if previous else None
            initialized_start = previous[2] if previous else None
            if rows is not None:
                conn.execute("DELETE FROM daily_costs WHERE subscription = ? AND day >= ? AND day < ?",
                             (subscription, start.isoformat(), end.isoformat()))
                conn.executemany("INSERT INTO daily_costs VALUES (?, ?, ?, ?, ?, ?)",
                                 ((subscription, row.day.isoformat(), row.group, row.resource_id, row.currency, str(row.amount))
                                  for row in rows))
                conn.executemany("INSERT INTO queried_days VALUES (?, ?) ON CONFLICT DO NOTHING",
                                 ((subscription, (start + timedelta(days=offset)).isoformat()) for offset in range((end - start).days)))
                successful_end = max(successful_end or "", end.isoformat())
                initialized_start = min(initialized_start or start.isoformat(), start.isoformat())
            conn.execute("""INSERT INTO refresh VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                            ON CONFLICT(subscription) DO UPDATE SET name = excluded.name,
                            status = excluded.status, attempted = excluded.attempted, from_day = excluded.from_day,
                            to_day = excluded.to_day, success_end = excluded.success_end, initialized_start = excluded.initialized_start""",
                         (subscription, name, status, attempted, start.isoformat(), end.isoformat(), successful_end, initialized_start))

    def history(self, subscription: str, start: date, end: date) -> tuple[dict, dict]:
        amount_by_scope = defaultdict(lambda: defaultdict(Decimal))
        resources = defaultdict(lambda: defaultdict(Decimal))
        with self.connect(snapshot=True) as conn:
            conditions = (subscription, start.isoformat(), end.isoformat())
            rows = conn.execute("SELECT day, group_name, resource_id, currency, amount FROM daily_costs "
                                "WHERE subscription = ? AND day >= ? AND day < ?", conditions).fetchall()
            covered = {date.fromisoformat(row[0]) for row in conn.execute(
                "SELECT day FROM queried_days WHERE subscription = ? AND day >= ? AND day < ?", conditions)}
        cutoff = {}
        for day, group, resource, currency, amount in rows:
            day = date.fromisoformat(day)
            amount_by_scope[Scope(subscription, group, currency)][day] += Decimal(amount)
            cutoff[currency] = max(cutoff.get(currency, day), day)
            if resource:
                resources[resource, currency][day] += Decimal(amount)

        def fill(days, currency):
            first = min(days)
            return {day: days.get(day, Decimal(0)) for day in covered if first <= day <= cutoff[currency]}

        return ({scope: fill(days, scope.currency) for scope, days in amount_by_scope.items()},
                {key: fill(days, key[1]) for key, days in resources.items()})

    def queried(self, subscription: str, start: date, end: date) -> set[date]:
        with self.connect() as conn:
            return {date.fromisoformat(row[0]) for row in conn.execute(
                "SELECT day FROM queried_days WHERE subscription = ? AND day >= ? AND day < ?",
                (subscription, start.isoformat(), end.isoformat()))}

    def resource_group_charges(self, scope: Scope, start: date, through: date) -> tuple[dict[str, Decimal], date | None]:
        """Sum observed charges for one resource group, including rows without a resource ID."""
        totals = defaultdict(Decimal)
        last_day = ""
        with self.connect(snapshot=True) as conn:
            rows = conn.execute(
                "SELECT resource_id, amount, day FROM daily_costs WHERE subscription = ? AND group_name = ? "
                "AND currency = ? AND day >= ? AND day <= ?",
                (scope.subscription_id, scope.resource_group, scope.currency, start.isoformat(), through.isoformat()),
            )
            for resource_id, amount, day in rows:
                totals[resource_id or ""] += Decimal(amount)
                last_day = max(last_day, day)
        return dict(totals), date.fromisoformat(last_day) if last_day else None

    def record_historical(self, subscription: str, name: str, start: date, end: date,
                          status: str, rows: list[DailyCost] | None) -> None:
        with self.connect(write=True) as conn:
            window = (subscription, start.isoformat(), end.isoformat())
            if rows is not None:
                covered = {row[0] for row in conn.execute(
                    "SELECT day FROM queried_days WHERE subscription = ? AND day >= ? AND day < ?", window)}
                conn.executemany("INSERT INTO daily_costs VALUES (?, ?, ?, ?, ?, ?)",
                                 ((subscription, row.day.isoformat(), row.group, row.resource_id, row.currency, str(row.amount))
                                  for row in rows if row.day.isoformat() not in covered))
                conn.executemany("INSERT INTO queried_days VALUES (?, ?) ON CONFLICT DO NOTHING", (
                    (subscription, (start + timedelta(days=offset)).isoformat()) for offset in range((end - start).days)
                ))
            conn.execute("""INSERT INTO historical_queries VALUES (?, ?, ?, ?, ?, ?)
                            ON CONFLICT(subscription, from_day, to_day) DO UPDATE SET
                            status = excluded.status, row_count = excluded.row_count
                            WHERE excluded.row_count IS NOT NULL OR historical_queries.row_count IS NULL""",
                         (subscription, name, *window[1:], status, len(rows) if rows is not None else None))

    def historical_coverage(self, subscription: str, start: date, end: date) -> dict:
        with self.connect(snapshot=True) as conn:
            window = (subscription, start.isoformat(), end.isoformat())
            queried = conn.execute("SELECT COUNT(*) FROM queried_days WHERE subscription = ? AND day >= ? AND day < ?",
                                   window).fetchone()[0]
            rows, first, last = conn.execute("SELECT COUNT(*), MIN(day), MAX(day) FROM daily_costs "
                                             "WHERE subscription = ? AND day >= ? AND day < ?", window).fetchone()
        return {"queried_days": queried, "rows": rows, "first_cost_day": first, "last_cost_day": last}

    def observed_group_costs(self, end: date) -> tuple[dict[Scope, dict[date, Decimal]], dict[str, str], dict[str, set[date]]]:
        """Return a consistent snapshot of reported costs before an exclusive cutoff."""
        totals = defaultdict(lambda: defaultdict(Decimal))
        covered = defaultdict(set)
        with self.connect(snapshot=True) as conn:
            names = dict(tuple(row) for row in conn.execute("SELECT DISTINCT subscription, name FROM historical_queries"))
            names.update(tuple(row) for row in conn.execute("SELECT subscription, name FROM refresh"))
            for subscription, day in conn.execute("SELECT subscription, day FROM queried_days WHERE day < ?", (end.isoformat(),)):
                covered[subscription].add(date.fromisoformat(day))
            rows = conn.execute("SELECT subscription, day, group_name, currency, amount FROM daily_costs WHERE day < ?",
                                (end.isoformat(),))
            for subscription, day, group, currency, amount in rows:
                totals[Scope(subscription, group, currency)][date.fromisoformat(day)] += Decimal(amount)
        return dict(totals), names, dict(covered)

    def coverage(self, subscriptions: list[str], start: date, end: date) -> list[dict]:
        return self.period_snapshot(subscriptions, start, end)[0]

    def charge_snapshot(self, subscriptions: list[str] | None, currency: str, start: date, end: date):
        charges = []
        covered = {}
        with self.connect(snapshot=True) as conn:
            if subscriptions is None:
                subscriptions = [row[0] for row in conn.execute("SELECT subscription FROM refresh")]
            for account in subscriptions:
                window = (account, start.isoformat(), end.isoformat())
                covered[account] = {day for day, in conn.execute(
                    "SELECT day FROM queried_days WHERE subscription = ? AND day >= ? AND day < ?", window)}
                charges.extend((account, day, group, resource, Decimal(amount)) for day, group, resource, amount in conn.execute(
                    "SELECT day, group_name, resource_id, amount FROM daily_costs "
                    "WHERE subscription = ? AND day >= ? AND day < ? AND currency = ?", (*window, currency)))
        return charges, covered

    def period_snapshot(self, subscriptions: list[str] | None, start: date, end: date) -> tuple[list[dict], dict[str, set[str]]]:
        results = []
        covered = {}
        with self.connect(snapshot=True) as conn:
            if subscriptions is None:
                subscriptions = [row[0] for row in conn.execute("SELECT subscription FROM refresh ORDER BY name")]
            for subscription in subscriptions:
                record = self.refresh_metadata(conn, subscription)
                if not record:
                    continue
                rows = conn.execute("SELECT day, currency, amount FROM daily_costs WHERE subscription = ? AND day >= ? AND day < ?",
                                    (subscription, start.isoformat(), end.isoformat())).fetchall()
                dates = {row[0] for row in conn.execute(
                    "SELECT day FROM queried_days WHERE subscription = ? AND day >= ? AND day < ?",
                    (subscription, start.isoformat(), end.isoformat()))}
                covered[subscription] = dates
                totals = defaultdict(Decimal)
                currency_dates = {}
                for day, currency, amount in rows:
                    totals[currency] += Decimal(amount)
                    currency_dates[currency] = max(currency_dates.get(currency, ""), day)
                results.append({"subscription_id": subscription, "subscription": record["name"], "status": record["status"],
                                "from_date": start.isoformat(), "through_date": (end - timedelta(days=1)).isoformat(),
                                "queried_days": len(dates), "last_reported_date": max(currency_dates.values(), default=None),
                                "last_attempt": record["attempted"], "rows": len(rows),
                                "totals": {currency: str(amount) for currency, amount in sorted(totals.items())},
                                "currency_dates": currency_dates})
        return results, covered

    def write_csv(self, subscriptions: list[str], start: date, end: date, *, filename: str = "azure_actual_costs.csv") -> Path:
        path = self.path.with_name(filename)
        path.parent.mkdir(parents=True, exist_ok=True)
        sql = """SELECT day, subscription, group_name, resource_id, currency, amount FROM daily_costs
                 WHERE subscription = ? AND day >= ? AND day < ? ORDER BY day, group_name, resource_id, currency"""
        with self.connect(snapshot=True) as conn, NamedTemporaryFile("w", encoding="utf-8", newline="", dir=path.parent, delete=False) as temporary:
            names = dict(tuple(row) for row in conn.execute("SELECT DISTINCT subscription, name FROM historical_queries"))
            names.update(tuple(row) for row in conn.execute("SELECT subscription, name FROM refresh"))
            writer = csv.writer(temporary)
            writer.writerow(("Date", "SubscriptionId", "SubscriptionName", "ResourceGroup", "ResourceId", "BillingCurrencyCode",
                             "CostInBillingCurrency", "BillingStatus"))
            for subscription in subscriptions:
                writer.writerows((day, key, names.get(key, key), group, resource, currency, amount, "reported")
                                 for day, key, group, resource, currency, amount in
                                 conn.execute(sql, (subscription, start.isoformat(), end.isoformat())))
        try:
            Path(temporary.name).replace(path)
        finally:
            Path(temporary.name).unlink(missing_ok=True)
        return path


def query_billing(azure: AzureCostConnector, subscription: str, start: date, end: date, *,
                  group_totals: bool = False) -> tuple[str, list[DailyCost] | None]:
    rows = None
    try:
        if group_totals:
            pages = azure.fetch_group_costs(start, end, retry_after_limit=65)
            status = "group_only"
        else:
            try:
                pages = azure.fetch_billing_costs(start, end)
                status = "collected"
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 400:
                    raise
                pages = azure.fetch_group_costs(start, end)
                status = "group_only"
        rows = normalize_billing(subscription, pages, start, end)
        if not rows:
            status = "no_cost_rows"
    except httpx.HTTPStatusError as exc:
        status = {400: "request_rejected", 401: "unauthorized", 403: "denied", 429: "rate_limited"}.get(
            exc.response.status_code, "unavailable")
    except AzureIdentityError:
        status = "unauthorized"
    except (httpx.HTTPError, ArithmeticError, KeyError, ValueError, TypeError):
        status = "unavailable"
    return status, rows


def refresh_subscription(store: BillingStore, subscription: str, name: str, today: date, *, days: int = LOOKBACK_DAYS,
                         force: bool = False) -> dict:
    previous = store.previous(subscription)
    now = time.time()
    target = today.isoformat()
    collected_today = previous.get("to_day") == target and previous.get("status") in {"collected", "no_cost_rows", "group_only"}
    backoff = previous.get("attempted", 0) + FAILED_RETRY_SECONDS > now
    start = today - timedelta(days=days)
    if not force and (collected_today or (previous and previous.get("to_day") == target and backoff)):
        return previous
    if not force and previous.get("success_end") and previous.get("initialized_start", "9999") <= start.isoformat():
        start = min(today, date.fromisoformat(previous["success_end"])) - timedelta(days=OVERLAP_DAYS)
        start = max(start, today - timedelta(days=days))

    with httpx.Client(timeout=35) as client:
        status, rows = query_billing(AzureCostConnector(subscription, client=client), subscription, start, today)
    store.record(subscription, name, start, today, now, status, rows)
    return store.previous(subscription)


class _PostgresConnection:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, statement, parameters=()):
        return self.connection.exec_driver_sql(statement.replace("?", "%s"), parameters)

    def executemany(self, statement, parameters):
        rows = list(parameters)
        if rows:
            self.connection.exec_driver_sql(statement.replace("?", "%s"), rows)


class PostgresBillingStore(BillingStore):
    def available(self) -> bool:
        return True

    @contextmanager
    def connect(self, *, write: bool = False, snapshot: bool = False):
        with engine.connect() as connection:
            if snapshot:
                connection = connection.execution_options(isolation_level="REPEATABLE READ")
            with connection.begin():
                if write:
                    connection.execute(text("SELECT pg_advisory_xact_lock(hashtext('azure-billing'))"))
                yield _PostgresConnection(connection)


billing_store = (PostgresBillingStore if engine.dialect.name == "postgresql" else BillingStore)(ROOT / "azure_billing.sqlite3")


def main():
    from backend.database import DATA_MODE

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=LOOKBACK_DAYS)
    parser.add_argument("--force", action="store_true", help="Re-fetch the requested window for every enabled subscription")
    args = parser.parse_args()
    if DATA_MODE != "live" or not 1 <= args.days <= 365:
        parser.error("Use live service-principal settings and request 1 to 365 days.")
    report = collect_tenant_billing(date.today(), days=args.days, force=args.force)
    print(json.dumps(report, indent=2))


def collect_tenant_billing(today: date, *, days: int = LOOKBACK_DAYS, force: bool = False) -> dict:
    accounts = [row for row in list_azure_subscriptions() if row["state"] == "Enabled"]
    if not accounts:
        raise AzureIdentityError("The service principal sees no enabled subscriptions.")
    with ThreadPoolExecutor(max_workers=2) as pool:
        for result in pool.map(lambda row: refresh_subscription(billing_store, row["id"], row["name"], today,
                                                                days=days, force=force), accounts):
            print(f'{result["name"]} · {result["status"]}', flush=True)
    subscriptions = [account["id"] for account in accounts]
    start = today - timedelta(days=days)
    path = billing_store.write_csv(subscriptions, start, today)
    report = billing_store.coverage(subscriptions, start, today)
    return {"csv": str(path), "coverage": report}


if __name__ == "__main__":
    main()
