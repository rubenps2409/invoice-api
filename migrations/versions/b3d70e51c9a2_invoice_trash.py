"""invoice trash

Revision ID: b3d70e51c9a2
Revises: a91c5e3d7b10
Create Date: 2026-12-25 03:40:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'b3d70e51c9a2'
down_revision: Union[str, Sequence[str], None] = 'a91c5e3d7b10'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('invoice_trash',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('deleted_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_invoice_trash_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_invoice_trash'))
    )
    op.create_index(op.f('ix_invoice_trash_deleted_at'), 'invoice_trash', ['deleted_at'], unique=False)
    op.create_index(op.f('ix_invoice_trash_user_id'), 'invoice_trash', ['user_id'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_invoice_trash_user_id'), table_name='invoice_trash')
    op.drop_index(op.f('ix_invoice_trash_deleted_at'), table_name='invoice_trash')
    op.drop_table('invoice_trash')
