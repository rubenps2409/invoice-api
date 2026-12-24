"""invoice database checks

Revision ID: f2b6d19a3c84
Revises: e41a9c0b7d52
Create Date: 2026-12-24 23:00:00.000000

"""
from typing import Sequence, Union

from alembic import op

revision: str = 'f2b6d19a3c84'
down_revision: Union[str, Sequence[str], None] = 'e41a9c0b7d52'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_check_constraint(
        op.f('ck_invoices_totals_add_up'),
        'invoices',
        'abs(base_amount + tax_amount - withholding_amount - total_amount) <= 0.01',
    )
    op.create_check_constraint(
        op.f('ck_invoices_currency_is_iso_shaped'),
        'invoices',
        "currency ~ '^[A-Z]{3}$'",
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f('ck_invoices_currency_is_iso_shaped'), 'invoices', type_='check')
    op.drop_constraint(op.f('ck_invoices_totals_add_up'), 'invoices', type_='check')
