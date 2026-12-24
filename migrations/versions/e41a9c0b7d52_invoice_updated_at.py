"""invoice updated_at

Revision ID: e41a9c0b7d52
Revises: 268b4e24e205
Create Date: 2026-12-24 22:10:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'e41a9c0b7d52'
down_revision: Union[str, Sequence[str], None] = '268b4e24e205'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # Existing rows start with updated_at = now(); there is no earlier edit time to recover.
    op.add_column('invoices', sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('invoices', 'updated_at')
