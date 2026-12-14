import os

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

load_dotenv(os.getenv("ZIG_ENV_FILE", ".env"))

DATA_MODE = os.getenv("ZIG_DATA_MODE", "demo").lower()
if DATA_MODE not in {"demo", "live"}:
    raise ValueError("ZIG_DATA_MODE must be demo or live")


class Base(DeclarativeBase):
    pass


def make_engine(url: str | None = None):
    database_url = url or os.getenv("DATABASE_URL") or ("sqlite:///./zig_live.db" if DATA_MODE == "live" else "sqlite:///./zig_intelligence.db")
    if DATA_MODE == "live" and any(name in database_url.lower() for name in ("zig_intelligence.db", "zig_hackathon_demo.db")):
        raise ValueError("Live mode cannot use the synthetic demo database")
    kwargs = {"connect_args": {"check_same_thread": False}} if database_url.startswith("sqlite") else {}
    return create_engine(database_url, pool_pre_ping=True, **kwargs)


engine = make_engine()
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def get_db():
    with SessionLocal() as session:
        yield session

