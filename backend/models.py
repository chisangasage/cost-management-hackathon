from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import JSON, Boolean, Date, DateTime, ForeignKey, Integer, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.database import Base


def utcnow():
    return datetime.now(timezone.utc)


class Provider(Base):
    __tablename__ = "providers"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)


class Subscription(Base):
    __tablename__ = "subscriptions"
    __table_args__ = (UniqueConstraint("provider_id", "external_account_id", name="uq_subscriptions_provider_account"),
                      UniqueConstraint("source", "external_ref", name="uq_subscription_source_ref"))
    id: Mapped[int] = mapped_column(primary_key=True)
    provider_id: Mapped[int] = mapped_column(ForeignKey("providers.id"))
    name: Mapped[str] = mapped_column(String(160))
    external_account_id: Mapped[str | None] = mapped_column(String(160))
    owner: Mapped[str | None] = mapped_column(String(160))
    owner_subject: Mapped[str | None] = mapped_column(String(36), index=True)
    license_key: Mapped[str | None] = mapped_column(String(240))
    department: Mapped[str | None] = mapped_column(String(100))
    billing_cycle: Mapped[str] = mapped_column(String(30), default="monthly")
    renewal_date: Mapped[date | None] = mapped_column(Date)
    recurring_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    synthetic: Mapped[bool] = mapped_column(Boolean, default=False)
    category: Mapped[str | None] = mapped_column(String(80))
    status: Mapped[str | None] = mapped_column(String(20))
    pricing_basis: Mapped[str] = mapped_column(String(20), default="flat", server_default="flat")
    seats: Mapped[int | None] = mapped_column(Integer)
    cost_status: Mapped[str] = mapped_column(String(20), default="estimated", server_default="estimated")
    reminder_days: Mapped[int] = mapped_column(Integer, default=30, server_default="30")
    reviewed_at: Mapped[date | None] = mapped_column(Date)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    renewal_decision: Mapped[str | None] = mapped_column(String(30))
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    source: Mapped[str] = mapped_column(String(20), default="manual", server_default="manual")
    external_ref: Mapped[str | None] = mapped_column(String(80))
    price_source: Mapped[str] = mapped_column(String(20), default="manual", server_default="manual")
    license_state: Mapped[str | None] = mapped_column(String(20))
    seats_assigned: Mapped[int | None] = mapped_column(Integer)
    provider: Mapped[Provider] = relationship()


class SubscriptionEvent(Base):
    __tablename__ = "subscription_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    subscription_id: Mapped[int] = mapped_column(ForeignKey("subscriptions.id"), index=True)
    kind: Mapped[str] = mapped_column(String(30))
    actor: Mapped[str] = mapped_column(String(160))
    details: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    dedupe_key: Mapped[str | None] = mapped_column(String(160), unique=True)


class SessionTicket(Base):
    __tablename__ = "session_tickets"
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(12))
    secret: Mapped[str] = mapped_column(String)
    expires_at: Mapped[int] = mapped_column(index=True)


class OperationState(Base):
    __tablename__ = "operation_state"
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)


class SourceSnapshot(Base):
    __tablename__ = "source_snapshots"
    source: Mapped[str] = mapped_column(String(80), primary_key=True)
    status: Mapped[str] = mapped_column(String(24))
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    succeeded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)


class RiskRecord(Base):
    __tablename__ = "risk_records"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    owner_subject: Mapped[str | None] = mapped_column(String(36), index=True)
    evidence: Mapped[dict] = mapped_column(JSON)
    version: Mapped[int] = mapped_column(default=1)
    current: Mapped[bool] = mapped_column(Boolean, default=True)
    decision: Mapped[str | None] = mapped_column(String(24))
    history: Mapped[list] = mapped_column(JSON, default=list)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RenewalDelivery(Base):
    __tablename__ = "renewal_deliveries"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    subscription_id: Mapped[int] = mapped_column(ForeignKey("subscriptions.id"), index=True)
    recipient: Mapped[str] = mapped_column(String(160))
    stage: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16))
    attempts: Mapped[list] = mapped_column(JSON, default=list)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SubscriptionSeat(Base):
    __tablename__ = "subscription_seats"
    __table_args__ = (UniqueConstraint("subscription_id", "user_id", name="uq_subscription_seat_user"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    subscription_id: Mapped[int] = mapped_column(ForeignKey("subscriptions.id"), index=True)
    user_id: Mapped[str] = mapped_column(String(80))
    display_name: Mapped[str | None] = mapped_column(String(256))
    user_principal_name: Mapped[str | None] = mapped_column(String(256))
    account_enabled: Mapped[bool | None] = mapped_column(Boolean)


class DirectoryUser(Base):
    __tablename__ = "directory_users"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    display_name: Mapped[str | None] = mapped_column(String(256))
    user_principal_name: Mapped[str | None] = mapped_column(String(256))
    mail: Mapped[str | None] = mapped_column(String(256))
    job_title: Mapped[str | None] = mapped_column(String(256))
    department: Mapped[str | None] = mapped_column(String(256))
    account_enabled: Mapped[bool | None] = mapped_column(Boolean)


class SyncRun(Base):
    __tablename__ = "sync_runs"
    kind: Mapped[str] = mapped_column(String(40), primary_key=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(500))
    detail: Mapped[dict | None] = mapped_column(JSON)


class Resource(Base):
    __tablename__ = "resources"
    __table_args__ = (UniqueConstraint("provider_id", "external_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    provider_id: Mapped[int] = mapped_column(ForeignKey("providers.id"))
    subscription_id: Mapped[int | None] = mapped_column(ForeignKey("subscriptions.id"))
    external_id: Mapped[str] = mapped_column(String(2048))
    name: Mapped[str] = mapped_column(String(512))
    kind: Mapped[str] = mapped_column(String(80))
    location: Mapped[str | None] = mapped_column(String(100))
    project: Mapped[str | None] = mapped_column(String(100))
    client: Mapped[str | None] = mapped_column(String(100))
    department: Mapped[str | None] = mapped_column(String(100))
    owner: Mapped[str | None] = mapped_column(String(160))
    status: Mapped[str] = mapped_column(String(30), default="active")
    utilization_pct: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    synthetic: Mapped[bool] = mapped_column(Boolean, default=False)
    provider: Mapped[Provider] = relationship()


class ChargeLine(Base):
    __tablename__ = "charge_lines"
    __table_args__ = (UniqueConstraint("provider_id", "source_key"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    provider_id: Mapped[int] = mapped_column(ForeignKey("providers.id"))
    resource_id: Mapped[int | None] = mapped_column(ForeignKey("resources.id"))
    subscription_id: Mapped[int | None] = mapped_column(ForeignKey("subscriptions.id"))
    usage_date: Mapped[date] = mapped_column(Date, index=True)
    source_key: Mapped[str] = mapped_column(String(240))
    source: Mapped[str] = mapped_column(String(100))
    amount: Mapped[Decimal] = mapped_column(Numeric(20, 8))
    currency: Mapped[str] = mapped_column(String(3))
    charge_type: Mapped[str] = mapped_column(String(30), default="usage")
    invoice_id: Mapped[str | None] = mapped_column(String(100))
    synthetic: Mapped[bool] = mapped_column(Boolean, default=False)
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class UsageDaily(Base):
    __tablename__ = "usage_daily"
    __table_args__ = (UniqueConstraint("resource_id", "usage_date", "metric"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    resource_id: Mapped[int] = mapped_column(ForeignKey("resources.id"))
    usage_date: Mapped[date] = mapped_column(Date)
    metric: Mapped[str] = mapped_column(String(80))
    quantity: Mapped[Decimal] = mapped_column(Numeric(20, 4))
    unit: Mapped[str] = mapped_column(String(40))


class Budget(Base):
    __tablename__ = "budgets"
    __table_args__ = (UniqueConstraint("name", "currency"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    monthly_limit: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    currency: Mapped[str] = mapped_column(String(3))
    synthetic: Mapped[bool] = mapped_column(Boolean, default=False)


class CreditPool(Base):
    __tablename__ = "credit_pools"
    __table_args__ = (UniqueConstraint("provider_id", "name", name="uq_credit_pool_provider_name"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    provider_id: Mapped[int] = mapped_column(ForeignKey("providers.id"))
    name: Mapped[str] = mapped_column(String(160))
    remaining: Mapped[Decimal] = mapped_column(Numeric(20, 4))
    unit: Mapped[str] = mapped_column(String(40))
    balance_as_of: Mapped[date] = mapped_column(Date)
    usage_metric: Mapped[str | None] = mapped_column(String(80))
    resource_external_id: Mapped[str | None] = mapped_column(String(2048))
    source: Mapped[str] = mapped_column(String(160))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ScopedBudget(Base):
    __tablename__ = "scoped_budgets"
    id: Mapped[int] = mapped_column(primary_key=True)
    provider_id: Mapped[int] = mapped_column(ForeignKey("providers.id"))
    subscription_id: Mapped[int] = mapped_column(ForeignKey("subscriptions.id"))
    scope_type: Mapped[str] = mapped_column(String(30))
    scope_key: Mapped[str] = mapped_column(String(200))
    external_id: Mapped[str] = mapped_column(String(2048), unique=True)
    name: Mapped[str] = mapped_column(String(160))
    monthly_limit: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    currency: Mapped[str] = mapped_column(String(3))
    source: Mapped[str] = mapped_column(String(30), default="Azure")
    refreshed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AlertDelivery(Base):
    __tablename__ = "alert_deliveries"
    __table_args__ = (UniqueConstraint("alert_id", "channel", name="uq_alert_delivery_channel"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    alert_id: Mapped[str] = mapped_column(String(300))
    channel: Mapped[str] = mapped_column(String(160))
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class IngestionRun(Base):
    __tablename__ = "ingestion_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(20))
    records_seen: Mapped[int] = mapped_column(Integer, default=0)
    records_inserted: Mapped[int] = mapped_column(Integer, default=0)
    records_updated: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(String(1000))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

