"""enforce one split rule per wallet or beneficiary

Revision ID: b3c4d5e6f708
Revises: a2b3c4d5e6f7
"""
from alembic import op
import sqlalchemy as sa

revision = "b3c4d5e6f708"
down_revision = "a2b3c4d5e6f7"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    metadata = sa.MetaData()
    savings_wallets = sa.Table("savings_wallets", metadata, autoload_with=connection)
    savings_rules = connection.execute(sa.text(
        "SELECT id, user_id, name, wallet_id FROM split_rules "
        "WHERE is_savings IS TRUE AND wallet_id IS NOT NULL ORDER BY id"
    )).mappings()
    seen_wallets = set()
    for rule in savings_rules:
        if rule["wallet_id"] in seen_wallets:
            result = connection.execute(savings_wallets.insert().values(
                user_id=rule["user_id"],
                name=(rule["name"] or "Savings")[:80],
                category="Savings",
                currency="NGN",
                is_active=True,
            ))
            connection.execute(sa.text("UPDATE split_rules SET wallet_id=:wallet_id WHERE id=:rule_id"), {
                "wallet_id": result.inserted_primary_key[0],
                "rule_id": rule["id"],
            })
        else:
            seen_wallets.add(rule["wallet_id"])

    duplicates = connection.execute(sa.text(
        "SELECT beneficiary_id FROM split_rules WHERE beneficiary_id IS NOT NULL AND is_savings IS FALSE "
        "GROUP BY beneficiary_id HAVING COUNT(*) > 1"
    )).scalars().all()
    for beneficiary_id in duplicates:
        ids = connection.execute(sa.text(
            "SELECT id FROM split_rules WHERE beneficiary_id=:beneficiary_id ORDER BY id"
        ), {"beneficiary_id": beneficiary_id}).scalars().all()
        for duplicate_id in ids[1:]:
            connection.execute(sa.text("UPDATE split_rules SET is_active=FALSE WHERE id=:rule_id"), {"rule_id": duplicate_id})

    op.create_index(
        "uq_split_rule_wallet_destination", "split_rules", ["wallet_id"], unique=True,
        sqlite_where=sa.text("wallet_id IS NOT NULL AND is_savings = 1 AND is_active = 1"),
        postgresql_where=sa.text("wallet_id IS NOT NULL AND is_savings IS TRUE AND is_active IS TRUE"),
    )
    op.create_index(
        "uq_split_rule_beneficiary_destination", "split_rules", ["beneficiary_id"], unique=True,
        sqlite_where=sa.text("beneficiary_id IS NOT NULL AND is_savings = 0 AND is_active = 1"),
        postgresql_where=sa.text("beneficiary_id IS NOT NULL AND is_savings IS FALSE AND is_active IS TRUE"),
    )


def downgrade():
    op.drop_index("uq_split_rule_beneficiary_destination", table_name="split_rules")
    op.drop_index("uq_split_rule_wallet_destination", table_name="split_rules")
