"""Turn registered subscriptions into recurring charge lines so Overview totals include them.

A subscription with a start date posts one charge per billing date, from its start date up to
today (or its end date). The billing day follows the renewal date when there is one, which is the
same convention the month-end forecast uses for known future charges. Rows are rebuilt from the
record each time, so editing an amount or range rewrites history instead of duplicating it.
"""

from calendar import monthrange
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models import ChargeLine, Subscription
from backend.subscription_records import billing_amount

SOURCE = "subscription-register"


def _on_day(year: int, month: int, day: int) -> date:
    return date(year, month, min(day, monthrange(year, month)[1]))


def billing_dates(record: Subscription, today: date) -> list[date]:
    if record.start_date is None:
        return []
    end = min(today, record.end_date) if record.end_date else today
    if record.status != "active" and record.end_date is None:
        stopped = record.updated_at.date() if record.updated_at else today
        end = min(end, stopped)
    anchor = record.renewal_date or record.start_date
    dates = []
    year, month = record.start_date.year, record.start_date.month
    if record.billing_cycle == "annual":
        for year in range(record.start_date.year, end.year + 1):
            day = _on_day(year, anchor.month, anchor.day)
            if record.start_date <= day <= end:
                dates.append(day)
        return dates
    while (year, month) <= (end.year, end.month):
        day = _on_day(year, month, anchor.day)
        if record.start_date <= day <= end:
            dates.append(day)
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return dates


def rebuild_charges(db: Session, record: Subscription, today: date) -> int:
    amount = billing_amount(record)
    measured_plan = record.source != "m365" or record.price_source == "manual"
    dates = billing_dates(record, today) if amount is not None and record.status != "archived" and measured_plan else []
    existing = {line.usage_date: line for line in db.scalars(select(ChargeLine).where(
        ChargeLine.source == SOURCE, ChargeLine.subscription_id == record.id))}
    for day in dates:
        line = existing.pop(day, None)
        if line is None:
            line = ChargeLine(subscription_id=record.id, usage_date=day,
                              source_key=f"subscription:{record.id}:{day.isoformat()}", source=SOURCE,
                              charge_type="recurring", synthetic=record.synthetic)
            db.add(line)
        line.provider_id, line.amount, line.currency = record.provider_id, amount, record.currency
    for line in existing.values():
        db.delete(line)
    return len(dates)


def rebuild_all(db: Session, today: date) -> int:
    records = db.scalars(select(Subscription).where(Subscription.external_account_id.is_(None),
                                                   Subscription.start_date.is_not(None))
                         .order_by(Subscription.id).with_for_update()).all()
    return sum(rebuild_charges(db, record, today) for record in records)
