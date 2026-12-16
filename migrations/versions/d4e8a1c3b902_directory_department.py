"""directory users department

Revision ID: d4e8a1c3b902
Revises: c7a24f9e1d05
"""
import sqlalchemy as sa
from alembic import op

revision = "d4e8a1c3b902"
down_revision = "c7a24f9e1d05"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("directory_users") as batch:
        batch.add_column(sa.Column("department", sa.String(256), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("directory_users") as batch:
        batch.drop_column("department")
