"""add HePaid collection accounts

Revision ID: 0c3d4e5f6a7b
Revises: 9b2c3d4e5f6a
"""
from alembic import op
import sqlalchemy as sa

revision = "0c3d4e5f6a7b"
down_revision = "9b2c3d4e5f6a"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "collection_accounts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("provider_reference", sa.String(100), nullable=False, unique=True),
        sa.Column("provider_account_id", sa.String(100), nullable=False, unique=True),
        sa.Column("account_number", sa.String(30), nullable=False),
        sa.Column("bank_code", sa.String(20), nullable=False),
        sa.Column("bank_name", sa.String(120), nullable=False),
        sa.Column("account_name", sa.String(120), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False, server_default="NGN"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("user_id", name="uq_collection_account_user"),
    )


def downgrade():
    op.drop_table("collection_accounts")
