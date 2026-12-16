from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models import ChargeLine, IngestionRun, Provider, Resource, Subscription, utcnow
from backend.schemas import ImportInput


def import_records(db: Session, payload: ImportInput, *, commit: bool = True) -> dict:
    run = IngestionRun(source=payload.source, status="running", records_seen=len(payload.records))
    db.add(run)
    db.flush()
    names = {row.provider for row in payload.records}
    providers = {row.name: row for row in db.scalars(select(Provider).where(Provider.name.in_(names)))}
    existing = {(provider_name, charge.source_key): charge for provider_name, charge in db.execute(
        select(Provider.name, ChargeLine).join(ChargeLine, ChargeLine.provider_id == Provider.id).where(Provider.name.in_(names), ChargeLine.source_key.in_({row.source_key for row in payload.records}))
    )}
    subscriptions = {(provider_id, account_id): subscription for provider_id, account_id, subscription in db.execute(
        select(Subscription.provider_id, Subscription.external_account_id, Subscription).where(Subscription.external_account_id.is_not(None))
    )}
    inserted = updated = 0
    for row in payload.records:
        provider = providers.get(row.provider)
        if provider is None:
            provider = Provider(name=row.provider)
            db.add(provider)
            db.flush()
            providers[row.provider] = provider
        subscription_id = None
        if row.subscription_external_id:
            account_id = row.subscription_external_id.lower()
            subscription = subscriptions.get((provider.id, account_id))
            if subscription is None:
                subscription = Subscription(provider_id=provider.id, external_account_id=account_id, name=account_id, currency=row.currency, synthetic=False)
                db.add(subscription)
                db.flush()
                subscriptions[(provider.id, account_id)] = subscription
            elif subscription.currency != row.currency:
                subscription.currency = row.currency
            subscription_id = subscription.id
        resource_id = None
        if row.resource_external_id:
            resource = db.scalar(select(Resource).where(Resource.provider_id == provider.id, Resource.external_id == row.resource_external_id))
            if resource is None:
                resource = Resource(provider_id=provider.id, subscription_id=subscription_id, external_id=row.resource_external_id, name=row.resource_external_id[-512:], kind="unknown", status="active")
                db.add(resource)
                db.flush()
            elif subscription_id and resource.subscription_id is None:
                resource.subscription_id = subscription_id
            resource_id = resource.id
        charge = existing.get((row.provider, row.source_key))
        if charge is None:
            charge = ChargeLine(provider_id=provider.id, resource_id=resource_id, subscription_id=subscription_id, usage_date=row.usage_date, source_key=row.source_key, source=payload.source, amount=row.amount, currency=row.currency, charge_type=row.charge_type, invoice_id=row.invoice_id, synthetic=False)
            db.add(charge)
            existing[(row.provider, row.source_key)] = charge
            inserted += 1
        elif (charge.amount, charge.currency, charge.usage_date, charge.charge_type, charge.resource_id, charge.subscription_id, charge.invoice_id) != (row.amount, row.currency, row.usage_date, row.charge_type, resource_id, subscription_id, row.invoice_id):
            charge.amount = row.amount
            charge.currency = row.currency
            charge.usage_date = row.usage_date
            charge.charge_type = row.charge_type
            charge.resource_id = resource_id
            charge.subscription_id = subscription_id
            charge.invoice_id = row.invoice_id
            charge.imported_at = utcnow()
            updated += 1
    run.records_inserted = inserted
    run.records_updated = updated
    run.status = "success"
    run.finished_at = utcnow()
    if commit:
        db.commit()
    else:
        db.flush()
    return {"run_id": run.id, "records_seen": len(payload.records), "records_inserted": inserted, "records_updated": updated, "unchanged": len(payload.records) - inserted - updated}

