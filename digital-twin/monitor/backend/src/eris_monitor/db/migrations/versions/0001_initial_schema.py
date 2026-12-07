"""Initial schema: the tables as ``Base.metadata.create_all`` built them before migrations were added.

Revision ID: 0001
Revises:
Create Date: 2026-12-07

A database created by an earlier version (create_all, no ``alembic_version`` table) has exactly these tables;
``Database.ensure_schema`` stamps it at this revision and then upgrades it. The ``outbox`` table here is the
earlier, never-used alert-bundle design; revision 0002 replaces it with the store-and-forward outbox.
The append-only triggers on the provenance graph are created here too (same DDL as ``Database.create_all``).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '0001'
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('action',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('alert_id', sa.String(length=40), nullable=True),
    sa.Column('event_id', sa.String(length=40), nullable=True),
    sa.Column('action', sa.String(length=48), nullable=False),
    sa.Column('hazard', sa.String(length=32), nullable=False),
    sa.Column('space', sa.String(length=64), nullable=False),
    sa.Column('proposer', sa.String(length=64), nullable=False),
    sa.Column('impact', sa.String(length=12), nullable=True),
    sa.Column('state', sa.String(length=20), nullable=False),
    sa.Column('reason_code', sa.String(length=40), nullable=True),
    sa.Column('reason', sa.Text(), nullable=True),
    sa.Column('expires_ts', sa.Float(), nullable=True),
    sa.Column('created_ts', sa.Float(), nullable=False),
    sa.Column('updated_ts', sa.Float(), nullable=False),
    sa.Column('last_decision_id', sa.String(length=40), nullable=True),
    sa.Column('payload', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('action', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_action_alert_id'), ['alert_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_action_created_ts'), ['created_ts'], unique=False)
        batch_op.create_index(batch_op.f('ix_action_state'), ['state'], unique=False)

    op.create_table('actuator_log',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('ts', sa.Float(), nullable=False),
    sa.Column('decision_id', sa.String(length=40), nullable=False),
    sa.Column('action_id', sa.String(length=40), nullable=False),
    sa.Column('action', sa.String(length=48), nullable=False),
    sa.Column('space', sa.String(length=64), nullable=False),
    sa.Column('command', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('result', sa.String(length=24), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('decision_id')
    )
    with op.batch_alter_table('actuator_log', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_actuator_log_ts'), ['ts'], unique=False)

    op.create_table('alert',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('event_id', sa.String(length=40), nullable=False),
    sa.Column('hazard', sa.String(length=32), nullable=False),
    sa.Column('severity', sa.String(length=10), nullable=False),
    sa.Column('status', sa.String(length=14), nullable=False),
    sa.Column('space', sa.String(length=64), nullable=False),
    sa.Column('camera', sa.String(length=64), nullable=True),
    sa.Column('sensor_id', sa.String(length=64), nullable=True),
    sa.Column('origin', sa.String(length=16), nullable=False),
    sa.Column('title', sa.String(length=200), nullable=False),
    sa.Column('explanation', sa.Text(), nullable=False),
    sa.Column('explanation_source', sa.String(length=16), nullable=False),
    sa.Column('explanation_model', sa.String(length=80), nullable=True),
    sa.Column('recommended_actions', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('citations', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('peak_confidence', sa.Float(), nullable=False),
    sa.Column('start_ts', sa.Float(), nullable=False),
    sa.Column('created_ts', sa.Float(), nullable=False),
    sa.Column('updated_ts', sa.Float(), nullable=False),
    sa.Column('ack_ts', sa.Float(), nullable=True),
    sa.Column('ack_by', sa.String(length=64), nullable=True),
    sa.Column('resolved_ts', sa.Float(), nullable=True),
    sa.Column('resolved_by', sa.String(length=64), nullable=True),
    sa.Column('disposition', sa.String(length=16), nullable=True),
    sa.Column('note', sa.Text(), nullable=True),
    sa.Column('evidence', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('recurrences', sa.Integer(), nullable=False),
    sa.Column('meta', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('event_id')
    )
    with op.batch_alter_table('alert', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_alert_created_ts'), ['created_ts'], unique=False)
        batch_op.create_index(batch_op.f('ix_alert_hazard'), ['hazard'], unique=False)
        batch_op.create_index(batch_op.f('ix_alert_status'), ['status'], unique=False)

    op.create_table('audit',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('ts', sa.Float(), nullable=False),
    sa.Column('actor', sa.String(length=64), nullable=False),
    sa.Column('verb', sa.String(length=40), nullable=False),
    sa.Column('target', sa.String(length=80), nullable=False),
    sa.Column('detail', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('audit', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_audit_ts'), ['ts'], unique=False)

    op.create_table('event',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('hazard', sa.String(length=32), nullable=False),
    sa.Column('space', sa.String(length=64), nullable=False),
    sa.Column('camera', sa.String(length=64), nullable=True),
    sa.Column('sensor_id', sa.String(length=64), nullable=False),
    sa.Column('origin', sa.String(length=16), nullable=False),
    sa.Column('start_ts', sa.Float(), nullable=False),
    sa.Column('end_ts', sa.Float(), nullable=True),
    sa.Column('peak_confidence', sa.Float(), nullable=False),
    sa.Column('state', sa.String(length=8), nullable=False),
    sa.Column('mode', sa.String(length=16), nullable=False),
    sa.Column('meta', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('event', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_event_hazard'), ['hazard'], unique=False)
        batch_op.create_index(batch_op.f('ix_event_start_ts'), ['start_ts'], unique=False)

    op.create_table('graph_edge',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('src', sa.String(length=80), nullable=False),
    sa.Column('type', sa.String(length=16), nullable=False),
    sa.Column('dst', sa.String(length=80), nullable=False),
    sa.Column('ts', sa.Float(), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('src', 'type', 'dst', name='uq_edge')
    )
    with op.batch_alter_table('graph_edge', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_graph_edge_dst'), ['dst'], unique=False)
        batch_op.create_index(batch_op.f('ix_graph_edge_src'), ['src'], unique=False)

    op.create_table('graph_node',
    sa.Column('id', sa.String(length=80), nullable=False),
    sa.Column('type', sa.String(length=24), nullable=False),
    sa.Column('ts', sa.Float(), nullable=False),
    sa.Column('payload', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('created_at', sa.Float(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('graph_node', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_graph_node_ts'), ['ts'], unique=False)
        batch_op.create_index(batch_op.f('ix_graph_node_type'), ['type'], unique=False)

    op.create_table('heartbeat',
    sa.Column('service', sa.String(length=48), nullable=False),
    sa.Column('ts', sa.Float(), nullable=False),
    sa.Column('status', sa.String(length=12), nullable=False),
    sa.Column('detail', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.PrimaryKeyConstraint('service')
    )
    op.create_table('kv',
    sa.Column('key', sa.String(length=80), nullable=False),
    sa.Column('value', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('updated_ts', sa.Float(), nullable=False),
    sa.PrimaryKeyConstraint('key')
    )
    op.create_table('operator',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('name', sa.String(length=80), nullable=False),
    sa.Column('role', sa.String(length=24), nullable=False),
    sa.Column('salt', sa.String(length=32), nullable=False),
    sa.Column('pin_hash', sa.String(length=64), nullable=False),
    sa.Column('active', sa.Integer(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('outbox',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('state', sa.String(length=10), nullable=False),
    sa.Column('sha256', sa.String(length=64), nullable=False),
    sa.Column('size', sa.Integer(), nullable=False),
    sa.Column('path', sa.String(length=300), nullable=False),
    sa.Column('attempts', sa.Integer(), nullable=False),
    sa.Column('last_error', sa.Text(), nullable=True),
    sa.Column('created_ts', sa.Float(), nullable=False),
    sa.Column('sent_ts', sa.Float(), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('outbox', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_outbox_state'), ['state'], unique=False)

    op.create_table('passage',
    sa.Column('id', sa.String(length=64), nullable=False),
    sa.Column('title', sa.String(length=200), nullable=False),
    sa.Column('hazards', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('source', sa.Text(), nullable=False),
    sa.Column('url', sa.Text(), nullable=True),
    sa.Column('text', sa.Text(), nullable=False),
    sa.Column('embedding', sa.LargeBinary(), nullable=True),
    sa.Column('embedding_model', sa.String(length=80), nullable=True),
    sa.Column('sha256', sa.String(length=64), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('sensor',
    sa.Column('id', sa.String(length=64), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('physical_id', sa.String(length=64), nullable=False),
    sa.Column('sensor_type', sa.String(length=32), nullable=False),
    sa.Column('space', sa.String(length=64), nullable=False),
    sa.Column('quantity', sa.String(length=64), nullable=True),
    sa.Column('unit', sa.String(length=16), nullable=True),
    sa.Column('public_key', sa.String(length=64), nullable=False),
    sa.Column('key_id', sa.String(length=16), nullable=False),
    sa.Column('status', sa.String(length=12), nullable=False),
    sa.Column('meta', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('created_ts', sa.Float(), nullable=False),
    sa.Column('updated_ts', sa.Float(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('sensor', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_sensor_space'), ['space'], unique=False)

    op.create_table('telemetry_sample',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('sensor_id', sa.String(length=64), nullable=False),
    sa.Column('ts', sa.Float(), nullable=False),
    sa.Column('value', sa.Float(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('telemetry_sample', schema=None) as batch_op:
        batch_op.create_index('ix_telemetry_sensor_ts', ['sensor_id', 'ts'], unique=False)

    # Append-only provenance graph: the database rejects UPDATE and DELETE (copied here, not imported, so this
    # revision keeps doing what it did when it was written).
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        for t in ("graph_node", "graph_edge"):
            for verb in ("UPDATE", "DELETE"):
                op.execute(f"CREATE TRIGGER IF NOT EXISTS {t}_no_{verb.lower()} BEFORE {verb} ON {t} "
                           f"BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END")
    elif dialect == "postgresql":
        op.execute("CREATE OR REPLACE FUNCTION yw_append_only() RETURNS trigger AS $$ "
                   "BEGIN RAISE EXCEPTION '% is append-only', TG_TABLE_NAME; END; $$ LANGUAGE plpgsql")
        for t in ("graph_node", "graph_edge"):
            op.execute(f"DROP TRIGGER IF EXISTS {t}_append_only ON {t}")
            op.execute(f"CREATE TRIGGER {t}_append_only BEFORE UPDATE OR DELETE ON {t} "
                       f"FOR EACH ROW EXECUTE FUNCTION yw_append_only()")



def downgrade() -> None:
    """Downgrade schema."""
    dialect = op.get_bind().dialect.name
    for t in ("graph_node", "graph_edge"):
        if dialect == "sqlite":
            op.execute(f"DROP TRIGGER IF EXISTS {t}_no_update")
            op.execute(f"DROP TRIGGER IF EXISTS {t}_no_delete")
        elif dialect == "postgresql":
            op.execute(f"DROP TRIGGER IF EXISTS {t}_append_only ON {t}")
    with op.batch_alter_table('telemetry_sample', schema=None) as batch_op:
        batch_op.drop_index('ix_telemetry_sensor_ts')

    op.drop_table('telemetry_sample')
    with op.batch_alter_table('sensor', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_sensor_space'))

    op.drop_table('sensor')
    op.drop_table('passage')
    with op.batch_alter_table('outbox', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_outbox_state'))

    op.drop_table('outbox')
    op.drop_table('operator')
    op.drop_table('kv')
    op.drop_table('heartbeat')
    with op.batch_alter_table('graph_node', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_graph_node_type'))
        batch_op.drop_index(batch_op.f('ix_graph_node_ts'))

    op.drop_table('graph_node')
    with op.batch_alter_table('graph_edge', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_graph_edge_src'))
        batch_op.drop_index(batch_op.f('ix_graph_edge_dst'))

    op.drop_table('graph_edge')
    with op.batch_alter_table('event', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_event_start_ts'))
        batch_op.drop_index(batch_op.f('ix_event_hazard'))

    op.drop_table('event')
    with op.batch_alter_table('audit', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_audit_ts'))

    op.drop_table('audit')
    with op.batch_alter_table('alert', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_alert_status'))
        batch_op.drop_index(batch_op.f('ix_alert_hazard'))
        batch_op.drop_index(batch_op.f('ix_alert_created_ts'))

    op.drop_table('alert')
    with op.batch_alter_table('actuator_log', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_actuator_log_ts'))

    op.drop_table('actuator_log')
    with op.batch_alter_table('action', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_action_state'))
        batch_op.drop_index(batch_op.f('ix_action_created_ts'))
        batch_op.drop_index(batch_op.f('ix_action_alert_id'))

    op.drop_table('action')
