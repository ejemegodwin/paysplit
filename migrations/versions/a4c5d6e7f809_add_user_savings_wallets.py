"""add user-managed savings wallets and link ledger/rules

Revision ID: a4c5d6e7f809
Revises: 8ab1c2d3e4f5
"""
from alembic import op
import sqlalchemy as sa

revision = "a4c5d6e7f809"
down_revision = "8ab1c2d3e4f5"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "savings_wallets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("category", sa.String(24), nullable=False, server_default="Savings"),
        sa.Column("description", sa.String(500)),
        sa.Column("target_amount_kobo", sa.Integer()),
        sa.Column("currency", sa.String(3), nullable=False, server_default="NGN"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_savings_wallets_user_id", "savings_wallets", ["user_id"])
    op.execute(sa.text(
        "INSERT INTO savings_wallets (user_id, name, category, currency, is_active) "
        "SELECT id, 'Savings', 'Savings', 'NGN', TRUE FROM users"
    ))

    with op.batch_alter_table("split_rules") as batch:
        batch.add_column(sa.Column("wallet_id", sa.Integer(), nullable=True))
        batch.create_foreign_key("fk_split_rules_wallet_id_savings_wallets", "savings_wallets", ["wallet_id"], ["id"], ondelete="SET NULL")
    op.execute(sa.text(
        "UPDATE split_rules SET wallet_id=(SELECT id FROM savings_wallets WHERE savings_wallets.user_id=split_rules.user_id ORDER BY id LIMIT 1) "
        "WHERE is_savings=TRUE"
    ))

    with op.batch_alter_table("ledger_accounts") as batch:
        batch.add_column(sa.Column("wallet_id", sa.Integer(), nullable=True))
        batch.create_foreign_key("fk_ledger_accounts_wallet_id_savings_wallets", "savings_wallets", ["wallet_id"], ["id"], ondelete="CASCADE")
        batch.drop_constraint("uq_ledger_account_owner_type", type_="unique")
        batch.create_unique_constraint("uq_ledger_account_owner_type_wallet", ["owner_user_id", "account_type", "wallet_id"])
    op.create_index("ix_ledger_accounts_wallet_id", "ledger_accounts", ["wallet_id"])
    op.execute(sa.text(
        "UPDATE ledger_accounts SET account_type='wallet', wallet_id=(SELECT id FROM savings_wallets WHERE savings_wallets.user_id=ledger_accounts.owner_user_id ORDER BY id LIMIT 1) "
        "WHERE account_type='savings'"
    ))


def downgrade():
    op.execute(sa.text("UPDATE ledger_accounts SET account_type='savings', wallet_id=NULL WHERE account_type='wallet'"))
    op.drop_index("ix_ledger_accounts_wallet_id", table_name="ledger_accounts")
    with op.batch_alter_table("ledger_accounts") as batch:
        batch.drop_constraint("uq_ledger_account_owner_type_wallet", type_="unique")
        batch.drop_constraint("fk_ledger_accounts_wallet_id_savings_wallets", type_="foreignkey")
        batch.drop_column("wallet_id")
        batch.create_unique_constraint("uq_ledger_account_owner_type", ["owner_user_id", "account_type"])
    with op.batch_alter_table("split_rules") as batch:
        batch.drop_constraint("fk_split_rules_wallet_id_savings_wallets", type_="foreignkey")
        batch.drop_column("wallet_id")
    op.drop_index("ix_savings_wallets_user_id", table_name="savings_wallets")
    op.drop_table("savings_wallets")
