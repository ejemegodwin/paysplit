"""add split engine tables

Revision ID: 8a1b2c3d4e5f
Revises: 6d1207daf855
"""
from alembic import op
import sqlalchemy as sa

revision = "8a1b2c3d4e5f"
down_revision = "6d1207daf855"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("beneficiaries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False), sa.Column("bank_code", sa.String(20), nullable=False),
        sa.Column("account_number", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False))
    op.create_index("ix_beneficiaries_user_id", "beneficiaries", ["user_id"])
    op.create_table("split_rules",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("beneficiary_id", sa.Integer(), sa.ForeignKey("beneficiaries.id", ondelete="SET NULL")),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("kind", sa.Enum("FIXED", "PERCENTAGE", name="rule_kind"), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False), sa.Column("is_savings", sa.Boolean(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False))
    op.create_index("ix_split_rules_user_id", "split_rules", ["user_id"])
    op.create_table("pay_cycles",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("cycle_key", sa.String(80), nullable=False), sa.Column("amount_kobo", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("user_id", "cycle_key", name="uq_cycle_user_key"))
    op.create_index("ix_pay_cycles_user_id", "pay_cycles", ["user_id"])
    op.create_table("ledger_entries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("cycle_id", sa.Integer(), sa.ForeignKey("pay_cycles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("rule_id", sa.Integer(), sa.ForeignKey("split_rules.id", ondelete="SET NULL")),
        sa.Column("amount_kobo", sa.Integer(), nullable=False), sa.Column("direction", sa.String(20), nullable=False),
        sa.Column("status", sa.Enum("PENDING", "COMPLETED", "FAILED", name="transfer_status"), nullable=False),
        sa.Column("provider_reference", sa.String(120), unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False))
    op.create_index("ix_ledger_entries_user_id", "ledger_entries", ["user_id"])
    op.create_index("ix_ledger_entries_cycle_id", "ledger_entries", ["cycle_id"])


def downgrade():
    op.drop_table("ledger_entries"); op.drop_index("ix_pay_cycles_user_id", table_name="pay_cycles"); op.drop_table("pay_cycles")
    op.drop_index("ix_split_rules_user_id", table_name="split_rules"); op.drop_table("split_rules")
    op.drop_index("ix_beneficiaries_user_id", table_name="beneficiaries"); op.drop_table("beneficiaries")
