"""Fill missing closed-month Azure Actual Cost history using the service principal."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from functools import partial
from itertools import groupby

import httpx

from backend.connectors.azure_costs import AzureCostConnector
from backend.connectors.azure_identity import AzureIdentityError, list_azure_subscriptions
from forecasting.accuracy import publish_report
from forecasting.azure_billing import BACKFILL_REPORT_PATH, billing_store, query_billing
from forecasting.data import day_range


def missing_windows(start: date, end: date, covered: set[date], *, months_per_query: int = 1):
    """Bound each contiguous missing interval by the requested calendar window size."""
    dates = day_range(start, (end - start).days)
    for (_, missing), values in groupby(dates, lambda day: (
        (day.year * 12 + day.month - 1) // months_per_query, day not in covered
    )):
        if missing:
            days = tuple(values)
            yield days[0], days[-1] + timedelta(days=1)


def backfill_subscription(account: dict, start: date, end: date, *, store=billing_store, group_totals: bool = False) -> dict:
    subscription, name = account["id"], account["name"]
    covered = store.queried(subscription, start, end)
    requests = []
    with httpx.Client(timeout=25) as client:
        azure = AzureCostConnector(subscription, client=client)

        def collect(first, last):
            status, rows = query_billing(azure, subscription, first, last, group_totals=group_totals)
            store.record_historical(subscription, name, first, last, status, rows)
            requests.append({"from": first.isoformat(), "through": (last - timedelta(days=1)).isoformat(),
                             "status": status, "rows": len(rows) if rows is not None else None})
            print(f"{name} | {first} through {last - timedelta(days=1)} | {status}"
                  f"{f' ({len(rows)} rows)' if rows is not None else ''}", flush=True)
            return status

        max_months = 3 if group_totals else 1
        for first, last in reversed(list(missing_windows(start, end, covered, months_per_query=max_months))):
            status = collect(first, last)
            if status == "request_rejected" and first.month != (last - timedelta(days=1)).month:
                for short_start, short_end in reversed(list(missing_windows(first, last, set()))):
                    status = collect(short_start, short_end)
                    if status in {"denied", "unauthorized"}:
                        break
            if status in {"denied", "unauthorized"}:
                break
    return {"subscription": name, "subscription_id": subscription,
            **store.historical_coverage(subscription, start, end), "previously_queried_days": len(covered),
            "requests": requests, "statuses": dict(Counter(row["status"] for row in requests))}


def main():
    from backend.database import DATA_MODE

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--months", type=int, default=8)
    parser.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    parser.add_argument("--group-totals", action="store_true", help="Collect resource-group totals for forecast history")
    parser.add_argument("--workers", type=int, choices=range(1, 4), default=3, help="Concurrent subscription requests")
    args = parser.parse_args()
    if DATA_MODE != "live" or not 1 <= args.months <= 24:
        parser.error("Use live service-principal settings and request 1 through 24 completed months.")
    end = args.as_of.replace(day=1)
    start = end
    for _ in range(args.months):
        start = (start - timedelta(days=1)).replace(day=1)
    try:
        accounts = [row for row in list_azure_subscriptions() if row["state"] == "Enabled"]
    except AzureIdentityError as exc:
        parser.exit(1, f"Azure backfill could not get enabled subscriptions: {exc}\n")
    if not accounts:
        parser.exit(1, "The service principal sees no enabled Azure subscriptions.\n")

    subscription_ids = [account["id"] for account in accounts]
    recent = billing_store.coverage(subscription_ids, end - timedelta(days=120), end)
    seen = {row["subscription_id"] for row in recent if row["rows"]}
    accounts.sort(key=lambda row: (row["id"] not in seen, row["name"].casefold()))
    print(f"Backfilling {len(accounts)} subscriptions from {start} through {end - timedelta(days=1)}.", flush=True)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        reports = list(pool.map(partial(backfill_subscription, start=start, end=end, group_totals=args.group_totals), accounts))
    path = billing_store.write_csv(subscription_ids, start, end, filename="azure_actual_costs_history.csv")
    publish_report(BACKFILL_REPORT_PATH, {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "from": start.isoformat(), "through": (end - timedelta(days=1)).isoformat(), "months": args.months,
        "requested_days": (end - start).days, "subscriptions": reports,
    })
    print(f"Saved {sum(row['rows'] for row in reports):,} cost records to {path}.", flush=True)


if __name__ == "__main__":
    main()
