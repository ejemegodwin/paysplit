"""add persistent login failure throttling

Revision ID: e8f901a2b3c4
Revises: d7f8091a2b3c
"""
from alembic import op
import sqlalchemy as sa

revision = "e8f901a2b3c4"
down_revision = "d7f8091a2b3c"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "auth_throttles",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("bucket_key", sa.String(64), nullable=False),
        sa.Column("failures", sa.Integer(), nullable=False),
        sa.Column("window_started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("bucket_key", name="uq_auth_throttles_bucket_key"),
    )


def downgrade():
    op.drop_table("auth_throttles")
