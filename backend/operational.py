"""Durable operational state shared by the API and background worker."""

import json
import os
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import select, text

from backend.database import SessionLocal, engine
from backend.models import OperationState


def data_directory() -> Path:
    return Path(os.getenv("ZIG_DATA_DIR") or Path(__file__).resolve().parents[1] / "data")


def business_date() -> date:
    return datetime.now(ZoneInfo("Africa/Lusaka")).date()


@contextmanager
def state_record(key: str, *, update: bool = False):
    with SessionLocal.begin() as db:
        if update:
            if engine.dialect.name == "postgresql":
                db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": key})
            elif engine.dialect.name == "sqlite":
                db.execute(text("BEGIN IMMEDIATE"))
        row = db.scalar(select(OperationState).where(OperationState.key == key))
        value = dict(row.payload) if row else {}
        yield value
        if update:
            serialized = json.loads(json.dumps(value, default=date.isoformat, allow_nan=False))
            if row:
                row.payload = serialized
            else:
                db.add(OperationState(key=key, payload=serialized))


@contextmanager
def exclusive_job(key: str):
    """Keep one hosted job active for a task across workers and restarts."""
    if engine.dialect.name != "postgresql":
        yield True
        return
    with engine.connect() as connection:
        acquired = connection.scalar(text("SELECT pg_try_advisory_lock(hashtext(:key))"), {"key": key})
        connection.commit()
        try:
            yield acquired
        finally:
            if acquired:
                connection.execute(text("SELECT pg_advisory_unlock(hashtext(:key))"), {"key": key})
                connection.commit()
