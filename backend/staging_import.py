"""Transfer approved contracts and their history from a live SQLite snapshot."""

import argparse
import json
import sqlite3
from pathlib import Path

from sqlalchemy import MetaData, Table, create_engine, select

from backend.database import DATA_MODE, SessionLocal, engine
from backend.models import OperationState, Provider, Subscription, SubscriptionEvent
from backend.operational import exclusive_job


def load_contracts(path: Path):
    if not path.is_file():
        raise ValueError("The approved source snapshot was not found.")
    source_engine = create_engine("sqlite://", creator=lambda: sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True))
    metadata = MetaData()
    try:
        with source_engine.connect() as source:
            source.exec_driver_sql("BEGIN")
            contracts = Table("subscriptions", metadata, autoload_with=source)
            providers = Table("providers", metadata, autoload_with=source)
            events = Table("subscription_events", metadata, autoload_with=source)
            query = select(contracts, providers.c.name.label("provider_name")).join(providers).where(
                contracts.c.synthetic.is_(False), contracts.c.external_account_id.is_(None))
            records = [dict(row) for row in source.execute(query).mappings()]
            history = [dict(row) for row in source.execute(select(events).where(events.c.subscription_id.in_(
                [record["id"] for record in records])).order_by(events.c.id)).mappings()]
            return records, history
    finally:
        source_engine.dispose()


def transfer(path: Path, *, apply: bool = False):
    records, history = load_contracts(path)
    result = {"contracts": len(records), "events": len(history), "applied": False}
    if not apply or not records:
        return result
    if DATA_MODE != "live" or engine.dialect.name != "postgresql":
        raise ValueError("The target must be a migrated live PostgreSQL database.")
    with exclusive_job("stage-contract-import") as acquired:
        if not acquired:
            raise ValueError("A contract transfer is already running.")
        with SessionLocal.begin() as db:
            imported = db.get(OperationState, "stage-contract-import")
            if imported:
                return {**imported.payload, "already_applied": True}
            if db.scalar(select(Subscription.id).where(Subscription.external_account_id.is_(None)).limit(1)):
                raise ValueError("The staging register already contains contracts.")
            providers = {row.name: row for row in db.scalars(select(Provider))}
            identities = {}
            excluded = {"id", "provider_id", "external_account_id"}
            for record in records:
                name = record["provider_name"]
                if name not in providers:
                    providers[name] = Provider(name=name)
                    db.add(providers[name])
                contract = Subscription(provider=providers[name], **{key: value for key, value in record.items()
                    if key in Subscription.__table__.columns and key not in excluded})
                db.add(contract)
                db.flush()
                identities[record["id"]] = contract.id
            for old in history:
                target_id = identities[old["subscription_id"]]
                details = dict(old["details"] or {})
                if details.get("action"):
                    details["action"] = f"#subscriptions/{target_id}"
                dedupe = old.get("dedupe_key")
                if dedupe:
                    dedupe = f"{target_id}:{dedupe.partition(':')[2]}"
                db.add(SubscriptionEvent(subscription_id=target_id, kind=old["kind"], actor=old["actor"],
                                         details=details, created_at=old["created_at"], dedupe_key=dedupe))
            result["applied"] = True
            db.add(OperationState(key="stage-contract-import", payload=result))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--apply", action="store_true", help="Import into a new live staging contract register")
    options = parser.parse_args()
    try:
        print(json.dumps(transfer(options.snapshot, apply=options.apply)))
    except ValueError as error:
        raise SystemExit(str(error)) from None
