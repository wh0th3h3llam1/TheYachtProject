"""Store-and-forward outbox for the optional shore copy.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-07

Replaces the ``outbox`` table of revision 0001 (an alert-bundle design that no code ever wrote to) with the
queue used by ``eris_monitor.sync``. If the old table holds rows anyway they are kept, renamed to
``outbox_legacy``, rather than dropped.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0002'
down_revision: Union[str, Sequence[str], None] = '0001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql')


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if 'outbox' in insp.get_table_names():
        cols = {c['name'] for c in insp.get_columns('outbox')}
        if 'topic' in cols:     # already the new shape (made by create_all of this version)
            return
        if 'ix_outbox_state' in {i['name'] for i in insp.get_indexes('outbox')}:
            op.drop_index('ix_outbox_state', table_name='outbox')
        if bind.execute(sa.text('SELECT COUNT(*) FROM outbox')).scalar():
            op.rename_table('outbox', 'outbox_legacy')
        else:
            op.drop_table('outbox')
    op.create_table(
        'outbox',
        sa.Column('id', sa.String(length=80), nullable=False),
        sa.Column('topic', sa.String(length=64), nullable=False),
        sa.Column('payload', JSON, nullable=False),
        sa.Column('created_ts', sa.Float(), nullable=False),
        sa.Column('attempts', sa.Integer(), nullable=False),
        sa.Column('next_try_ts', sa.Float(), nullable=False),
        sa.Column('sent_ts', sa.Float(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_outbox_sent_created', 'outbox', ['sent_ts', 'created_ts'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_outbox_sent_created', table_name='outbox')
    op.drop_table('outbox')
    op.create_table(
        'outbox',
        sa.Column('id', sa.String(length=40), nullable=False),
        sa.Column('state', sa.String(length=10), nullable=False),
        sa.Column('sha256', sa.String(length=64), nullable=False),
        sa.Column('size', sa.Integer(), nullable=False),
        sa.Column('path', sa.String(length=300), nullable=False),
        sa.Column('attempts', sa.Integer(), nullable=False),
        sa.Column('last_error', sa.Text(), nullable=True),
        sa.Column('created_ts', sa.Float(), nullable=False),
        sa.Column('sent_ts', sa.Float(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_outbox_state', 'outbox', ['state'], unique=False)
