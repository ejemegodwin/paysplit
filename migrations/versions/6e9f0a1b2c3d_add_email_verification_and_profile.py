"""add email verification and onboarding profile fields

Revision ID: 6e9f0a1b2c3d
Revises: 5d8e9f0a1b2c
"""
from alembic import op
import sqlalchemy as sa

revision = "6e9f0a1b2c3d"
down_revision = "5d8e9f0a1b2c"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("first_name", sa.String(80), nullable=False, server_default="PaySplit"))
    op.add_column("users", sa.Column("last_name", sa.String(80), nullable=False, server_default="User"))
    op.add_column("users", sa.Column("email_verified", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("users", sa.Column("country", sa.String(2), nullable=True))
    op.add_column("users", sa.Column("phone_number", sa.String(20), nullable=True))
    op.add_column("users", sa.Column("expected_salary_day", sa.Integer(), nullable=True))
    op.create_table(
        "auth_action_tokens",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("purpose", sa.String(32), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_auth_action_tokens_user_id", "auth_action_tokens", ["user_id"])


def downgrade():
    op.drop_table("auth_action_tokens")
    op.drop_column("users", "expected_salary_day")
    op.drop_column("users", "phone_number")
    op.drop_column("users", "country")
    op.drop_column("users", "email_verified")
    op.drop_column("users", "last_name")
    op.drop_column("users", "first_name")
