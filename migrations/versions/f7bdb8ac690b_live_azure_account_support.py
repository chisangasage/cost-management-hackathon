"""live_azure_account_support

Revision ID: f7bdb8ac690b
Revises: 5f7136478caf
"""
from alembic import op
import sqlalchemy as sa


revision = 'f7bdb8ac690b'
down_revision = '5f7136478caf'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('resources') as batch:
        batch.alter_column('external_id', existing_type=sa.String(length=160), type_=sa.String(length=2048), existing_nullable=False)
        batch.alter_column('name', existing_type=sa.String(length=160), type_=sa.String(length=512), existing_nullable=False)
    with op.batch_alter_table('subscriptions') as batch:
        batch.create_unique_constraint('uq_subscriptions_provider_account', ['provider_id', 'external_account_id'])


def downgrade():
    with op.batch_alter_table('subscriptions') as batch:
        batch.drop_constraint('uq_subscriptions_provider_account', type_='unique')
    with op.batch_alter_table('resources') as batch:
        batch.alter_column('name', existing_type=sa.String(length=512), type_=sa.String(length=160), existing_nullable=False)
        batch.alter_column('external_id', existing_type=sa.String(length=2048), type_=sa.String(length=160), existing_nullable=False)

