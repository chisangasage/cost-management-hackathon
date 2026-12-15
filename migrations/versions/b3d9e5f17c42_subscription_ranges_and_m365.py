"""Add subscription billing ranges, Microsoft 365 sync fields and seat holders."""

from alembic import op
import sqlalchemy as sa

revision = "b3d9e5f17c42"
down_revision = "af6e10b2d381"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("subscriptions") as batch:
        batch.add_column(sa.Column("start_date", sa.Date()))
        batch.add_column(sa.Column("end_date", sa.Date()))
        batch.add_column(sa.Column("source", sa.String(20), nullable=False, server_default="manual"))
        batch.add_column(sa.Column("external_ref", sa.String(80)))
        batch.add_column(sa.Column("price_source", sa.String(20), nullable=False, server_default="manual"))
        batch.add_column(sa.Column("license_state", sa.String(20)))
        batch.add_column(sa.Column("seats_assigned", sa.Integer()))
        batch.create_unique_constraint("uq_subscription_source_ref", ["source", "external_ref"])
    op.create_table(
        "subscription_seats",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("subscription_id", sa.Integer(), sa.ForeignKey("subscriptions.id"), nullable=False),
        sa.Column("user_id", sa.String(80), nullable=False),
        sa.Column("display_name", sa.String(256)),
        sa.Column("user_principal_name", sa.String(256)),
        sa.Column("account_enabled", sa.Boolean()),
        sa.UniqueConstraint("subscription_id", "user_id", name="uq_subscription_seat_user"),
    )
    op.create_index("ix_subscription_seats_subscription_id", "subscription_seats", ["subscription_id"])


def downgrade():
    op.drop_table("subscription_seats")
    with op.batch_alter_table("subscriptions") as batch:
        batch.drop_constraint("uq_subscription_source_ref", type_="unique")
        for name in ("seats_assigned", "license_state", "price_source", "external_ref", "source", "end_date", "start_date"):
            batch.drop_column(name)
