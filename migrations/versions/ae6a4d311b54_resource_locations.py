"""Store Azure inventory locations for spend breakdowns."""

import sqlalchemy as sa
from alembic import op

revision = "ae6a4d311b54"
down_revision = "fc51c92167e3"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("resources", sa.Column("location", sa.String(100)))


def downgrade():
    with op.batch_alter_table("resources") as batch:
        batch.drop_column("location")
