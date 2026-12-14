import argparse
import random
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import DATA_MODE, SessionLocal, engine
from backend.models import Base, Budget, ChargeLine, Provider, Resource, Subscription, SubscriptionEvent, UsageDaily, utcnow
from backend.renewals import enqueue_renewals
from backend.subscription_records import snapshot


def seed(db: Session, end: date = date(2026, 12, 3)) -> int:
    if DATA_MODE == "live":
        raise RuntimeError("Synthetic seed is disabled in live mode")
    if db.scalar(select(ChargeLine.id).where(ChargeLine.source == "synthetic-seed").limit(1)):
        return 0
    rng = random.Random(42)
    providers = {name: Provider(name=name) for name in ("Azure", "OpenAI", "SaaS")}
    db.add_all(providers.values())
    db.flush()
    subscriptions = [
        Subscription(provider_id=providers["Azure"].id, external_account_id="demo-azure", name="Azure cloud", owner="Platform team", department="Engineering", currency="USD", synthetic=True),
        Subscription(provider_id=providers["OpenAI"].id, external_account_id="demo-openai-api", name="OpenAI API", owner="AI team", department="Engineering", currency="USD", synthetic=True),
        Subscription(provider_id=providers["SaaS"].id, name="Design seats", owner="Operations", department="Operations", recurring_amount=Decimal("80"), renewal_date=end.replace(day=18), currency="USD", synthetic=True, category="Design", status="active", cost_status="confirmed", reviewed_at=end, updated_at=utcnow()),
    ]
    db.add_all(subscriptions)
    db.flush()
    resources = [
        Resource(provider_id=providers["Azure"].id, subscription_id=subscriptions[0].id, external_id="vm-prod-01", name="Production VM", kind="virtual_machine", project="Core platform", department="Engineering", owner="Platform team", utilization_pct=Decimal("63"), synthetic=True),
        Resource(provider_id=providers["Azure"].id, subscription_id=subscriptions[0].id, external_id="storage-01", name="Application storage", kind="storage", project="Core platform", department="Engineering", owner="Platform team", utilization_pct=Decimal("45"), synthetic=True),
        Resource(provider_id=providers["Azure"].id, subscription_id=subscriptions[0].id, external_id="vm-idle-01", name="Idle test VM", kind="virtual_machine", project="Sandbox", department="Engineering", owner=None, utilization_pct=Decimal("2"), synthetic=True),
        Resource(provider_id=providers["OpenAI"].id, subscription_id=subscriptions[1].id, external_id="api-01", name="AI API workload", kind="api", project="Product AI", department="Engineering", owner="AI team", utilization_pct=None, synthetic=True),
    ]
    db.add_all(resources)
    db.add(Budget(name="All providers", monthly_limit=Decimal("420"), currency="USD", synthetic=True))
    db.flush()
    charges = []
    usage = []
    start = end - timedelta(days=364)
    for offset in range(365):
        day = start + timedelta(days=offset)
        weekday_factor = 1.17 if day.weekday() < 5 else 0.78
        growth = 1 + offset / 850
        spike = 5 if day == end - timedelta(days=9) else 1
        daily = [
            (resources[0], Decimal(str(round(4.4 * weekday_factor * rng.uniform(.92, 1.08), 4))), "runtime", Decimal("24"), "hour"),
            (resources[1], Decimal(str(round(1.15 * rng.uniform(.95, 1.05), 4))), "storage", Decimal("120"), "GB"),
            (resources[2], Decimal("2.40"), "runtime", Decimal("24"), "hour"),
            (resources[3], Decimal(str(round(5.2 * growth * weekday_factor * rng.uniform(.82, 1.18) * spike, 4))), "tokens", Decimal(str(round(500000 * growth * weekday_factor))), "token"),
        ]
        for resource, amount, metric, quantity, unit in daily:
            charges.append(ChargeLine(provider_id=resource.provider_id, resource_id=resource.id, subscription_id=resource.subscription_id, usage_date=day, source_key=f"seed:{day}:{resource.external_id}", source="synthetic-seed", amount=amount, currency="USD", charge_type="usage", synthetic=True))
            usage.append(UsageDaily(resource_id=resource.id, usage_date=day, metric=metric, quantity=quantity, unit=unit))
        if day.day == 18:
            charges.append(ChargeLine(provider_id=providers["SaaS"].id, subscription_id=subscriptions[2].id, usage_date=day, source_key=f"seed:{day}:design-seats", source="synthetic-seed", amount=Decimal("80"), currency="USD", charge_type="recurring", synthetic=True))
    db.add_all(charges + usage)
    db.commit()
    return len(charges)


def seed_showcase(db: Session, today: date):
    if DATA_MODE != "demo":
        raise RuntimeError("Showcase records are available only in demo mode")
    examples = [
        ("Microsoft", "Microsoft 365 Business Premium", "IT Operations", "Operations", "Productivity", "active", "annual", "228", 32, 12, 30, "confirmed"),
        ("Microsoft", "Azure DevOps Basic", "Platform team", "Engineering", "Developer tools", "active", "monthly", "6", 18, 24, 14, "confirmed"),
        ("OpenAI", "ChatGPT Business", "AI team", "Engineering", "AI", "active", "monthly", "30", 10, 6, 14, "estimated"),
        ("Anthropic", "Claude Team", None, "Delivery", "AI", "active", "monthly", "30", 7, -2, 30, "estimated"),
        ("Anthropic", "Claude API spending agreement", "Delivery Ops", "Delivery", "AI", "active", "monthly", None, None, None, 30, "estimated"),
        ("Atlassian", "Jira Premium", "Delivery Ops", "Delivery", "Developer tools", "cancelled", "annual", "960", None, 35, 30, "confirmed"),
        ("Figma", "Figma Organization", "Design team", "Product", "Design", "active", "annual", "480", None, 44, 30, "confirmed"),
        ("Miro", "Miro Business", "Delivery Ops", "Delivery", "Collaboration", "active", "monthly", "160", None, 9, 21, "estimated"),
    ]
    for vendor, name, owner, department, category, status, cycle, amount, seats, due, lead, cost_status in examples:
        if db.scalar(select(Subscription.id).where(Subscription.name == name, Subscription.synthetic)):
            continue
        provider = db.scalar(select(Provider).where(Provider.name == vendor))
        if provider is None:
            provider = Provider(name=vendor)
        record = Subscription(provider=provider, name=name, owner=owner, department=department, category=category,
                              status=status, billing_cycle=cycle, recurring_amount=Decimal(amount) if amount else None,
                              pricing_basis="per_seat" if seats else "flat", seats=seats, currency="USD",
                              cost_status=cost_status, reminder_days=lead, synthetic=True, updated_at=utcnow(),
                              renewal_date=today + timedelta(days=due) if due is not None else None,
                              reviewed_at=today - timedelta(days=120 if vendor == "Anthropic" else 10))
        db.add(record)
        db.flush()
        db.add(SubscriptionEvent(subscription_id=record.id, kind="created", actor="Demo setup", details=snapshot(record)))
    count = enqueue_renewals(db, today)
    db.commit()
    return count


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--end-date", type=date.fromisoformat, default=date(2026, 12, 3))
    parser.add_argument("--showcase", action="store_true")
    args = parser.parse_args()
    Base.metadata.create_all(engine)
    with SessionLocal() as session:
        print(f"Inserted {seed(session, args.end_date)} synthetic charge lines")
        if args.showcase:
            print(f"Published {seed_showcase(session, date.today())} sample renewal reminders")
