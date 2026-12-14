"""Deduplicate outbound alerts by alert and channel."""
from alembic import op
import sqlalchemy as sa

revision = "d0c3f4418a2b"
down_revision = "c9e7b2f35a10"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "alert_deliveries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("alert_id", sa.String(300), nullable=False),
        sa.Column("channel", sa.String(160), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("alert_id", "channel", name="uq_alert_delivery_channel"),
    )


def downgrade():
    op.drop_table("alert_deliveries")
