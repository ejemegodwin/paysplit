"""add split rule priority

Revision ID: 2a5b6c7d8e9f
Revises: 1d4e5f6a7b8c
"""
from alembic import op
import sqlalchemy as sa

revision = "2a5b6c7d8e9f"
down_revision = "1d4e5f6a7b8c"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "split_rules",
        sa.Column("priority", sa.Integer(), server_default="10", nullable=False),
    )


def downgrade():
    op.drop_column("split_rules", "priority")
