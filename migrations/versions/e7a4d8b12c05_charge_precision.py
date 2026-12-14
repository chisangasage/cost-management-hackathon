"""Keep enough decimal precision for idempotent provider cost imports."""
from alembic import op
import sqlalchemy as sa

revision = "e7a4d8b12c05"
down_revision = "d0c3f4418a2b"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("charge_lines") as batch:
        batch.alter_column("amount", existing_type=sa.Numeric(18, 4), type_=sa.Numeric(20, 8), existing_nullable=False)


def downgrade():
    with op.batch_alter_table("charge_lines") as batch:
        batch.alter_column("amount", existing_type=sa.Numeric(20, 8), type_=sa.Numeric(18, 4), existing_nullable=False)
