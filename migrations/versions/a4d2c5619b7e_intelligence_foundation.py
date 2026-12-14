"""Add client allocation and explicit credit balances."""
from alembic import op
import sqlalchemy as sa

revision = "a4d2c5619b7e"
down_revision = "f7bdb8ac690b"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("resources") as batch:
        batch.add_column(sa.Column("client", sa.String(length=100), nullable=True))
    op.create_table(
        "credit_pools",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("provider_id", sa.Integer(), sa.ForeignKey("providers.id"), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("remaining", sa.Numeric(20, 4), nullable=False),
        sa.Column("unit", sa.String(length=40), nullable=False),
        sa.Column("balance_as_of", sa.Date(), nullable=False),
        sa.Column("usage_metric", sa.String(length=80), nullable=True),
        sa.Column("resource_external_id", sa.String(length=2048), nullable=True),
        sa.Column("source", sa.String(length=160), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("provider_id", "name", name="uq_credit_pool_provider_name"),
    )


def downgrade():
    op.drop_table("credit_pools")
    with op.batch_alter_table("resources") as batch:
        batch.drop_column("client")
