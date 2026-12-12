"""add HePaid webhook event idempotency records

Revision ID: 1d4e5f6a7b8c
Revises: 0c3d4e5f6a7b
"""
from alembic import op
import sqlalchemy as sa

revision = "1d4e5f6a7b8c"
down_revision = "0c3d4e5f6a7b"
branch_labels = None
depends_on = None


def upgrade():
    if op.get_bind().dialect.name == "postgresql":
        op.execute("ALTER TYPE transfer_status ADD VALUE IF NOT EXISTS 'REVERSED'")
    op.create_table(
        "webhook_receipts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("provider_event_id", sa.String(120), nullable=False, unique=True),
        sa.Column("event_type", sa.String(80), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def downgrade():
    op.drop_table("webhook_receipts")
