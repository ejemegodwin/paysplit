"""add admin password reset tokens

Revision ID: f901a2b3c4d5
Revises: e8f901a2b3c4
"""
from alembic import op
import sqlalchemy as sa

revision = "f901a2b3c4d5"
down_revision = "e8f901a2b3c4"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "admin_action_tokens",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("admin_id", sa.Integer(), sa.ForeignKey("admin_users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("token_hash", name="uq_admin_action_tokens_hash"),
    )
    op.create_index("ix_admin_action_tokens_admin_id", "admin_action_tokens", ["admin_id"])


def downgrade():
    op.drop_index("ix_admin_action_tokens_admin_id", table_name="admin_action_tokens")
    op.drop_table("admin_action_tokens")
