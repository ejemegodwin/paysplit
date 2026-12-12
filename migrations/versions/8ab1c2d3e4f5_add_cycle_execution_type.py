"""distinguish automatic and manual cycle executions

Revision ID: 8ab1c2d3e4f5
Revises: 7fa0b1c2d3e4
"""
from alembic import op
import sqlalchemy as sa

revision = "8ab1c2d3e4f5"
down_revision = "7fa0b1c2d3e4"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("pay_cycles", sa.Column("execution_type", sa.String(20), nullable=False, server_default="automatic"))
    op.execute(sa.text(
        """UPDATE pay_cycles SET execution_type='simulation'
           WHERE EXISTS (
             SELECT 1 FROM ledger_entries
             WHERE ledger_entries.cycle_id=pay_cycles.id
               AND ledger_entries.direction='income'
               AND ledger_entries.provider_reference LIKE 'local-simulation:%'
           )"""
    ))


def downgrade():
    op.drop_column("pay_cycles", "execution_type")
