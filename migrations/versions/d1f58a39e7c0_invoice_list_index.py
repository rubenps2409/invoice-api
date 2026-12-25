"""index for the default invoice list

Revision ID: d1f58a39e7c0
Revises: c0e47f28d6b9
Create Date: 2026-12-25 16:10:00.000000

"""
from typing import Sequence, Union

from alembic import op


revision: str = 'd1f58a39e7c0'
down_revision: Union[str, Sequence[str], None] = 'c0e47f28d6b9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_index(
        'ix_invoices_user_id_issue_date_id', 'invoices', ['user_id', 'issue_date', 'id'], unique=False
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_invoices_user_id_issue_date_id', table_name='invoices')
