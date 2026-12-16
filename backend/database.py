import os

from dotenv import load_dotenv
from sqlalchemy import create_engine, select
from sqlalchemy.orm import DeclarativeBase, sessionmaker

load_dotenv(os.getenv("ZIG_ENV_FILE", ".env"))

DATA_MODE = "live"
if os.getenv("ZIG_DATA_MODE", DATA_MODE).lower() != DATA_MODE:
    raise ValueError("Cost Management supports only ZIG_DATA_MODE=live.")


class Base(DeclarativeBase):
    pass


def make_engine(url: str | None = None):
    database_url = url or os.getenv("DATABASE_URL") or "sqlite:///./zig_live.db"
    if any(name in database_url.lower() for name in ("zig_intelligence.db", "zig_hackathon_demo.db")):
        raise ValueError("Choose a database with live records.")
    if os.getenv("ZIG_HOSTED") == "1" and not database_url.startswith("postgresql+psycopg://"):
        raise ValueError("Hosted Cost Management requires PostgreSQL.")
    kwargs = {"connect_args": {"check_same_thread": False}} if database_url.startswith("sqlite") else {}
    return create_engine(database_url, pool_pre_ping=True, **kwargs)


engine = make_engine()
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def verify_live_database():
    from backend.models import Budget, ChargeLine, Resource, Subscription

    with SessionLocal() as db:
        for model in (ChargeLine, Subscription, Resource, Budget):
            if db.scalar(select(model.id).where(model.synthetic.is_(True)).limit(1)) is not None:
                raise RuntimeError(f"The configured database contains synthetic {model.__tablename__}. Select a live database.")


def get_db():
    with SessionLocal() as session:
        yield session

