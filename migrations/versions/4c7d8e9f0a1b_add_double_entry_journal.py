"""add double-entry journal and backfill existing activity

Revision ID: 4c7d8e9f0a1b
Revises: 3b6c7d8e9f0a
"""
from alembic import op
import sqlalchemy as sa

revision = "4c7d8e9f0a1b"
down_revision = "3b6c7d8e9f0a"
branch_labels = None
depends_on = None


def upgrade():
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if not inspector.has_table("ledger_accounts"):
        op.create_table(
            "ledger_accounts",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
            sa.Column("account_type", sa.String(32), nullable=False),
            sa.Column("currency", sa.String(3), nullable=False, server_default="NGN"),
            sa.UniqueConstraint("owner_user_id", "account_type", name="uq_ledger_account_owner_type"),
        )
        op.create_index("ix_ledger_accounts_owner_user_id", "ledger_accounts", ["owner_user_id"])
    if not inspector.has_table("ledger_postings"):
        op.create_table(
            "ledger_postings",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("ledger_entry_id", sa.Integer(), sa.ForeignKey("ledger_entries.id", ondelete="CASCADE"), nullable=False),
            sa.Column("event_key", sa.String(160), nullable=False),
            sa.Column("account_id", sa.Integer(), sa.ForeignKey("ledger_accounts.id"), nullable=False),
            sa.Column("side", sa.String(6), nullable=False),
            sa.Column("amount_kobo", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.UniqueConstraint("event_key", "side", name="uq_ledger_posting_event_side"),
            sa.CheckConstraint("side IN ('debit', 'credit')", name="ck_ledger_posting_side"),
            sa.CheckConstraint("amount_kobo > 0", name="ck_ledger_posting_amount_positive"),
        )
        op.create_index("ix_ledger_postings_ledger_entry_id", "ledger_postings", ["ledger_entry_id"])
        op.create_index("ix_ledger_postings_account_id", "ledger_postings", ["account_id"])

    metadata = sa.MetaData()
    accounts = sa.Table("ledger_accounts", metadata, autoload_with=conn)
    postings = sa.Table("ledger_postings", metadata, autoload_with=conn)
    account_cache = {}

    def account(owner_id, account_type):
        key = (owner_id, account_type)
        if key not in account_cache:
            condition = accounts.c.owner_user_id.is_(None) if owner_id is None else accounts.c.owner_user_id == owner_id
            existing = conn.execute(sa.select(accounts.c.id).where(
                condition, accounts.c.account_type == account_type,
            )).scalar_one_or_none()
            if existing is None:
                result = conn.execute(accounts.insert().values(
                    owner_user_id=owner_id, account_type=account_type, currency="NGN",
                ))
                existing = result.inserted_primary_key[0]
            account_cache[key] = existing
        return account_cache[key]

    def journal(entry_id, key, debit_account, credit_account, amount):
        if amount <= 0:
            return
        if conn.execute(sa.select(postings.c.ledger_entry_id).where(postings.c.event_key == key)).first():
            return
        conn.execute(postings.insert(), [
            {"ledger_entry_id": entry_id, "event_key": key, "account_id": debit_account,
             "side": "debit", "amount_kobo": amount},
            {"ledger_entry_id": entry_id, "event_key": key, "account_id": credit_account,
             "side": "credit", "amount_kobo": amount},
        ])

    rows = conn.execute(sa.text(
        "SELECT id, user_id, amount_kobo, direction, status FROM ledger_entries ORDER BY id"
    )).mappings()
    for row in rows:
        entry_id, user_id, amount = row["id"], row["user_id"], row["amount_kobo"]
        direction, status = row["direction"].lower(), row["status"].lower()
        salary = account(user_id, "salary")
        clearing = account(None, "provider_clearing")
        if direction == "income":
            journal(entry_id, f"backfill:{entry_id}:received", clearing, salary, amount)
        elif direction == "savings":
            journal(entry_id, f"backfill:{entry_id}:savings", salary, account(user_id, "savings"), amount)
        elif direction == "transfer":
            payout_pending = account(None, "payout_pending")
            journal(entry_id, f"backfill:{entry_id}:allocation", salary, payout_pending, amount)
            if status in {"completed", "reversed"}:
                journal(entry_id, f"backfill:{entry_id}:settled", payout_pending, clearing, amount)
            if status == "failed":
                journal(entry_id, f"backfill:{entry_id}:failed-refund", payout_pending, salary, amount)
            elif status == "reversed":
                journal(entry_id, f"backfill:{entry_id}:reversed-refund", clearing, salary, amount)

    with op.batch_alter_table("wallets") as batch_op:
        batch_op.drop_column("balance_kobo")
        batch_op.drop_column("savings_balance_kobo")


def downgrade():
    with op.batch_alter_table("wallets") as batch_op:
        batch_op.add_column(sa.Column("balance_kobo", sa.Integer(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("savings_balance_kobo", sa.Integer(), nullable=False, server_default="0"))

    conn = op.get_bind()
    balances = conn.execute(sa.text(
        """SELECT w.id, w.user_id,
           COALESCE(SUM(CASE WHEN a.account_type = 'salary' AND p.side = 'credit' THEN p.amount_kobo
                             WHEN a.account_type = 'salary' AND p.side = 'debit' THEN -p.amount_kobo ELSE 0 END), 0) AS salary,
           COALESCE(SUM(CASE WHEN a.account_type = 'savings' AND p.side = 'credit' THEN p.amount_kobo
                             WHEN a.account_type = 'savings' AND p.side = 'debit' THEN -p.amount_kobo ELSE 0 END), 0) AS savings
           FROM wallets w
           LEFT JOIN ledger_accounts a ON a.owner_user_id = w.user_id
           LEFT JOIN ledger_postings p ON p.account_id = a.id
           GROUP BY w.id, w.user_id"""
    )).mappings()
    for row in balances:
        conn.execute(sa.text(
            "UPDATE wallets SET balance_kobo=:salary, savings_balance_kobo=:savings WHERE id=:wallet_id"
        ), {"salary": row["salary"], "savings": row["savings"], "wallet_id": row["id"]})

    op.drop_table("ledger_postings")
    op.drop_index("ix_ledger_accounts_owner_user_id", table_name="ledger_accounts")
    op.drop_table("ledger_accounts")
