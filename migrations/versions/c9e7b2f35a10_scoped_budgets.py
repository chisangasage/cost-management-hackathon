"""Track provider budgets at their actual scope."""
from alembic import op
import sqlalchemy as sa

revision = "c9e7b2f35a10"
down_revision = "a4d2c5619b7e"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "scoped_budgets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("provider_id", sa.Integer(), sa.ForeignKey("providers.id"), nullable=False),
        sa.Column("subscription_id", sa.Integer(), sa.ForeignKey("subscriptions.id"), nullable=False),
        sa.Column("scope_type", sa.String(30), nullable=False),
        sa.Column("scope_key", sa.String(200), nullable=False),
        sa.Column("external_id", sa.String(2048), nullable=False, unique=True),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("monthly_limit", sa.Numeric(18, 4), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("source", sa.String(30), nullable=False),
        sa.Column("refreshed_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("scoped_budgets")
