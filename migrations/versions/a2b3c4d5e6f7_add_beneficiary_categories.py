"""add beneficiary categories and payment metadata

Revision ID: a2b3c4d5e6f7
Revises: f901a2b3c4d5
"""
from alembic import op
import sqlalchemy as sa

revision = "a2b3c4d5e6f7"
down_revision = "f901a2b3c4d5"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("beneficiaries", sa.Column("category", sa.String(24), nullable=False, server_default="Other"))
    op.add_column("beneficiaries", sa.Column("bank_name", sa.String(120), nullable=True))
    op.add_column("beneficiaries", sa.Column("narration", sa.String(120), nullable=True))


def downgrade():
    op.drop_column("beneficiaries", "narration")
    op.drop_column("beneficiaries", "bank_name")
    op.drop_column("beneficiaries", "category")
