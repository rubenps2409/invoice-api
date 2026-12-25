"""invoice due date and paid_at

Revision ID: a91c5e3d7b10
Revises: f2b6d19a3c84
Create Date: 2026-12-25 03:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'a91c5e3d7b10'
down_revision: Union[str, Sequence[str], None] = 'f2b6d19a3c84'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('invoices', sa.Column('due_date', sa.Date(), nullable=True))
    op.add_column('invoices', sa.Column('paid_at', sa.DateTime(timezone=True), nullable=True))
    # Invoices already marked paid have no recorded payment time: use their last update.
    op.execute("UPDATE invoices SET paid_at = updated_at WHERE status = 'paid'")
    op.create_check_constraint(
        op.f('ck_invoices_due_date_not_before_issue_date'),
        'invoices',
        'due_date IS NULL OR due_date >= issue_date',
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(
        op.f('ck_invoices_due_date_not_before_issue_date'), 'invoices', type_='check'
    )
    op.drop_column('invoices', 'paid_at')
    op.drop_column('invoices', 'due_date')
