"""add user token version for session revocation

Revision ID: 7fa0b1c2d3e4
Revises: 6e9f0a1b2c3d
"""
from alembic import op
import sqlalchemy as sa

revision = "7fa0b1c2d3e4"
down_revision = "6e9f0a1b2c3d"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("token_version", sa.Integer(), nullable=False, server_default="0"))


def downgrade():
    op.drop_column("users", "token_version")
