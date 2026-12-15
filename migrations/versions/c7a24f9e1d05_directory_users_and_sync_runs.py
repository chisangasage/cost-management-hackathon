"""Cache tenant users for owner assignment and record when each background sync last ran."""

from alembic import op
import sqlalchemy as sa

revision = "c7a24f9e1d05"
down_revision = "b3d9e5f17c42"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "directory_users",
        sa.Column("id", sa.String(80), primary_key=True),
        sa.Column("display_name", sa.String(256)),
        sa.Column("user_principal_name", sa.String(256)),
        sa.Column("mail", sa.String(256)),
        sa.Column("job_title", sa.String(256)),
        sa.Column("account_enabled", sa.Boolean()),
    )
    op.create_table(
        "sync_runs",
        sa.Column("kind", sa.String(40), primary_key=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True)),
        sa.Column("last_success_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.String(500)),
        sa.Column("detail", sa.JSON()),
    )


def downgrade():
    op.drop_table("sync_runs")
    op.drop_table("directory_users")
