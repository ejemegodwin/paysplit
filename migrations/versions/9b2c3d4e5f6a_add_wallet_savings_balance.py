"""add separate wallet savings balance

Revision ID: 9b2c3d4e5f6a
Revises: 8a1b2c3d4e5f
"""
from alembic import op
import sqlalchemy as sa

revision = "9b2c3d4e5f6a"
down_revision = "8a1b2c3d4e5f"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("wallets", sa.Column("savings_balance_kobo", sa.Integer(), server_default="0", nullable=False))


def downgrade():
    op.drop_column("wallets", "savings_balance_kobo")
