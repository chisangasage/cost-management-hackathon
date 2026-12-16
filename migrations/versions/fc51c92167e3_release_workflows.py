"""Persist ZigOS sessions, source snapshots, decisions and delivery history."""

from alembic import op
import sqlalchemy as sa

from backend.models import OperationState, RenewalDelivery, RiskRecord, SessionTicket, SourceSnapshot

revision = "fc51c92167e3"
down_revision = "af6e10b2d381"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("subscriptions", sa.Column("owner_subject", sa.String(36)))
    op.add_column("subscriptions", sa.Column("license_key", sa.String(240)))
    op.create_index("ix_subscriptions_owner_subject", "subscriptions", ["owner_subject"])
    for model in (SessionTicket, OperationState, SourceSnapshot, RiskRecord, RenewalDelivery):
        model.__table__.create(op.get_bind())
    op.execute("""CREATE TABLE daily_costs (
        subscription TEXT, day TEXT, group_name TEXT, resource_id TEXT, currency TEXT, amount TEXT,
        PRIMARY KEY(subscription, day, group_name, resource_id, currency))""")
    op.execute("""CREATE TABLE refresh (
        subscription TEXT PRIMARY KEY, name TEXT, status TEXT, attempted DOUBLE PRECISION,
        from_day TEXT, to_day TEXT, success_end TEXT, initialized_start TEXT)""")
    op.execute("""CREATE TABLE queried_days (subscription TEXT, day TEXT, PRIMARY KEY(subscription, day))""")
    op.execute("""CREATE TABLE historical_queries (
        subscription TEXT, name TEXT, from_day TEXT, to_day TEXT, status TEXT, row_count INTEGER,
        PRIMARY KEY(subscription, from_day, to_day))""")


def downgrade():
    for table in ("historical_queries", "queried_days", "refresh", "daily_costs"):
        op.drop_table(table)
    for model in (RenewalDelivery, RiskRecord, SourceSnapshot, OperationState, SessionTicket):
        model.__table__.drop(op.get_bind())
    op.drop_index("ix_subscriptions_owner_subject", table_name="subscriptions")
    with op.batch_alter_table("subscriptions") as batch:
        batch.drop_column("license_key")
        batch.drop_column("owner_subject")
