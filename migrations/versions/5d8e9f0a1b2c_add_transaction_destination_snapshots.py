"""add source and destination snapshots to transactions

Revision ID: 5d8e9f0a1b2c
Revises: 4c7d8e9f0a1b
"""
from alembic import op
import sqlalchemy as sa

revision = "5d8e9f0a1b2c"
down_revision = "4c7d8e9f0a1b"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("ledger_entries", sa.Column("source_name", sa.String(120), nullable=True))
    op.add_column("ledger_entries", sa.Column("source_detail", sa.String(160), nullable=True))
    op.add_column("ledger_entries", sa.Column("destination_name", sa.String(120), nullable=True))
    op.add_column("ledger_entries", sa.Column("destination_detail", sa.String(160), nullable=True))

    conn = op.get_bind()
    rows = conn.execute(sa.text(
        """SELECT e.id, e.direction, e.provider_reference, r.name AS rule_name,
                  r.is_savings, b.name AS beneficiary_name, b.bank_code, b.account_number
           FROM ledger_entries e
           LEFT JOIN split_rules r ON r.id = e.rule_id
           LEFT JOIN beneficiaries b ON b.id = r.beneficiary_id
           ORDER BY e.id"""
    )).mappings()
    for row in rows:
        direction = row["direction"]
        if direction == "income":
            source_name = "Local salary simulation" if (row["provider_reference"] or "").startswith("local-simulation:") else "Salary payer"
            source_detail = row["provider_reference"]
            destination_name = "Salary account"
            destination_detail = "PaySplit collection account"
        else:
            source_name = "Salary account"
            source_detail = "PaySplit collection balance"
            if row["is_savings"]:
                destination_name = row["rule_name"] or "Savings"
                destination_detail = "PaySplit savings wallet"
            else:
                destination_name = row["beneficiary_name"] or row["rule_name"] or "Beneficiary unavailable"
                if row["bank_code"] and row["account_number"]:
                    destination_detail = f"Bank code {row['bank_code']}; account ending {row['account_number'][-4:]}"
                else:
                    destination_detail = "Beneficiary details unavailable"
        conn.execute(sa.text(
            """UPDATE ledger_entries SET source_name=:source_name, source_detail=:source_detail,
               destination_name=:destination_name, destination_detail=:destination_detail WHERE id=:id"""
        ), {
            "source_name": source_name, "source_detail": source_detail,
            "destination_name": destination_name, "destination_detail": destination_detail,
            "id": row["id"],
        })


def downgrade():
    op.drop_column("ledger_entries", "destination_detail")
    op.drop_column("ledger_entries", "destination_name")
    op.drop_column("ledger_entries", "source_detail")
    op.drop_column("ledger_entries", "source_name")
