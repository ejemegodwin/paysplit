"""record skipped split allocations

Revision ID: 3b6c7d8e9f0a
Revises: 2a5b6c7d8e9f
"""
from alembic import op
import sqlalchemy as sa

revision = "3b6c7d8e9f0a"
down_revision = "2a5b6c7d8e9f"
branch_labels = None
depends_on = None


def upgrade():
    if op.get_bind().dialect.name == "postgresql":
        op.execute("ALTER TYPE transfer_status ADD VALUE IF NOT EXISTS 'SKIPPED'")
    op.add_column("ledger_entries", sa.Column("available_amount_kobo", sa.Integer(), nullable=True))
    op.add_column("ledger_entries", sa.Column("reason", sa.String(120), nullable=True))


def downgrade():
    op.drop_column("ledger_entries", "reason")
    op.drop_column("ledger_entries", "available_amount_kobo")
