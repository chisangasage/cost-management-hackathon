"""Read daily VM CPU utilization from Azure Monitor for the selected subscription."""

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

import httpx
from sqlalchemy import select

from backend.connectors.azure_identity import ARM, azure_token
from backend.models import IngestionRun, Resource, UsageDaily, utcnow


def fetch_vm_cpu(subscription_id: str, resources: list[Resource], start: date, end: date, client: httpx.Client | None = None, token_getter=azure_token):
    if end <= start:
        raise ValueError("end must be after start")
    client = client or httpx.Client(timeout=60)
    token = token_getter(subscription_id)
    prefix = f"/subscriptions/{subscription_id.lower()}/"
    records, raw, errors = [], [], []
    for resource in resources:
        if resource.kind.lower() != "microsoft.compute/virtualmachines" or not resource.external_id.lower().startswith(prefix):
            continue
        cursor = start
        while cursor < end:
            stop = min(cursor + timedelta(days=30), end)
            params = {
                "api-version": "2023-10-01", "metricnames": "Percentage CPU", "metricnamespace": "Microsoft.Compute/virtualMachines",
                "timespan": f"{datetime.combine(cursor, time(), timezone.utc):%Y-%m-%dT%H:%M:%SZ}/{datetime.combine(stop, time(), timezone.utc):%Y-%m-%dT%H:%M:%SZ}",
                "interval": "P1D", "aggregation": "Average",
            }
            url = f"{ARM}{resource.external_id}/providers/Microsoft.Insights/metrics"
            try:
                response = client.get(url, params=params, headers={"Authorization": f"Bearer {token}"})
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                errors.append({"resource": resource.external_id, "status": exc.response.status_code})
                cursor = stop
                continue
            except httpx.RequestError as exc:
                errors.append({"resource": resource.external_id, "error": type(exc).__name__})
                cursor = stop
                continue
            page = response.json()
            raw.append({"resource_id": resource.external_id, "start": cursor.isoformat(), "end": stop.isoformat(), "response": page})
            for metric in page.get("value", []):
                if metric.get("name", {}).get("value") != "Percentage CPU" or metric.get("unit") != "Percent":
                    continue
                for series in metric.get("timeseries", []):
                    for point in series.get("data", []):
                        average = point.get("average")
                        if average is None:
                            continue
                        day = date.fromisoformat(point["timeStamp"][:10])
                        if cursor <= day < stop and 0 <= Decimal(str(average)) <= 100:
                            records.append((resource.id, day, Decimal(str(average)).quantize(Decimal("0.0001"))))
            cursor = stop
    return records, raw, errors


def upsert_vm_cpu(db, records: list[tuple[int, date, Decimal]], source: str, as_of: date) -> dict:
    inserted = updated = 0
    affected = set()
    for resource_id, day, quantity in records:
        usage = db.scalar(select(UsageDaily).where(UsageDaily.resource_id == resource_id, UsageDaily.usage_date == day, UsageDaily.metric == "cpu-percent"))
        if usage is None:
            db.add(UsageDaily(resource_id=resource_id, usage_date=day, metric="cpu-percent", quantity=quantity, unit="percent"))
            inserted += 1
        elif usage.quantity != quantity or usage.unit != "percent":
            usage.quantity, usage.unit = quantity, "percent"
            updated += 1
        affected.add(resource_id)
    db.flush()
    for resource_id in affected:
        values = db.scalars(select(UsageDaily.quantity).where(UsageDaily.resource_id == resource_id, UsageDaily.metric == "cpu-percent", UsageDaily.usage_date >= as_of - timedelta(days=28), UsageDaily.usage_date < as_of)).all()
        resource = db.get(Resource, resource_id)
        resource.utilization_pct = (sum(values, Decimal(0)) / len(values)).quantize(Decimal("0.01")) if len(values) >= 7 else None
    db.add(IngestionRun(source=source, status="success", records_seen=len(records), records_inserted=inserted, records_updated=updated, finished_at=utcnow()))
    db.commit()
    return {"records_seen": len(records), "records_inserted": inserted, "records_updated": updated, "unchanged": len(records) - inserted - updated, "resources": len(affected)}
