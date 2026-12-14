"""Add contract metadata and the subscription audit and reminder history."""

from alembic import op
import sqlalchemy as sa

revision = "af6e10b2d381"
down_revision = "e7a4d8b12c05"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("subscriptions") as batch:
        batch.add_column(sa.Column("category", sa.String(80)))
        batch.add_column(sa.Column("status", sa.String(20)))
        batch.add_column(sa.Column("pricing_basis", sa.String(20), nullable=False, server_default="flat"))
        batch.add_column(sa.Column("seats", sa.Integer()))
        batch.add_column(sa.Column("cost_status", sa.String(20), nullable=False, server_default="estimated"))
        batch.add_column(sa.Column("reminder_days", sa.Integer(), nullable=False, server_default="30"))
        batch.add_column(sa.Column("reviewed_at", sa.Date()))
        batch.add_column(sa.Column("updated_at", sa.DateTime(timezone=True)))
        batch.add_column(sa.Column("renewal_decision", sa.String(30)))
    op.create_table(
        "subscription_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("subscription_id", sa.Integer(), sa.ForeignKey("subscriptions.id"), nullable=False),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("actor", sa.String(160), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("dedupe_key", sa.String(160), unique=True),
    )
    op.create_index("ix_subscription_events_subscription_id", "subscription_events", ["subscription_id"])


def downgrade():
    op.drop_table("subscription_events")
    with op.batch_alter_table("subscriptions") as batch:
        for name in ("renewal_decision", "updated_at", "reviewed_at", "reminder_days", "cost_status",
                     "seats", "pricing_basis", "status", "category"):
            batch.drop_column(name)
