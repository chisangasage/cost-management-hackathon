import csv
import hashlib
import json
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import TextIO

from backend.schemas import ChargeInput


def read_cost_csv(path: Path, provider: str | None = None, azure_export: bool = False) -> list[ChargeInput]:
    """Read a canonical CSV or a common Azure Cost Management export layout."""
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return parse_cost_csv(handle, provider, azure_export)


def parse_cost_csv(handle: TextIO, provider: str | None = None, azure_export: bool = False, *, strict: bool = False) -> list[ChargeInput]:
    charges = []
    occurrence: dict[str, int] = defaultdict(int)
    reader = csv.DictReader(handle)
    if not reader.fieldnames:
        raise ValueError("CSV has no header")
    for row in reader:
        if azure_export:
            amount = row.get("CostInBillingCurrency") or row.get("Cost")
            currency = row.get("BillingCurrencyCode") or row.get("Currency")
            day = row.get("Date") or row.get("UsageDate")
            resource = row.get("ResourceId") or None
            subscription_id = row.get("SubscriptionId") or row.get("subscription_id")
            charge_type = (row.get("ChargeType") or "usage").lower()
            record_id = row.get("BillingRecordId") or row.get("RowId")
            item_provider = provider or "Azure"
        else:
            amount = row.get("amount") or row.get("cost")
            currency = row.get("currency")
            day = row.get("usage_date") or row.get("date")
            resource = row.get("resource_external_id") or row.get("resource_id") or None
            subscription_id = row.get("subscription_external_id") or row.get("subscription_id")
            charge_type = (row.get("charge_type") or "usage").lower()
            record_id = row.get("source_key") or row.get("billing_record_id")
            item_provider = provider or row.get("provider")
        if not amount or not currency or not day or not item_provider:
            raise ValueError(f"CSV row {reader.line_num} lacks provider, date, amount, or currency")
        if strict and (not record_id or not (row.get("InvoiceId") or row.get("invoice_id"))):
            raise ValueError(f"CSV row {reader.line_num} requires a stable source key and invoice ID")
        if not record_id:
            fingerprint = json.dumps(row, sort_keys=True)
            occurrence[fingerprint] += 1
            record_id = "content:" + hashlib.sha256(f"{fingerprint}:{occurrence[fingerprint]}".encode()).hexdigest()
        if azure_export:
            record_id = f"azure:{record_id}"
        charges.append(ChargeInput(provider=item_provider, source_key=record_id, usage_date=date.fromisoformat(day[:10]), amount=amount, currency=currency, charge_type=charge_type if charge_type in {"usage", "recurring", "credit", "refund", "tax", "adjustment"} else "adjustment", resource_external_id=resource, subscription_external_id=subscription_id.lower() if subscription_id else None, invoice_id=row.get("InvoiceId") or row.get("invoice_id")))
    if not charges:
        raise ValueError("CSV contains no charges")
    return charges

