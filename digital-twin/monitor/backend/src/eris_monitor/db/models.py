"""Relational schema.

Two kinds of tables:

* ``graph_node`` and ``graph_edge`` are the provenance graph. They are append-only: database
  triggers reject every UPDATE and DELETE, so a record that has been written cannot be
  edited afterwards, by the application or by hand.
* Everything else is operational state that does change (alert status, pending approvals,
  the sensor registry, telemetry history, the sync outbox).

The same models run on SQLite (single box, default) and PostgreSQL (Compose deployment).
"""
from __future__ import annotations

from sqlalchemy import JSON, Float, Index, Integer, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

JsonCol = JSON().with_variant(JSONB(), "postgresql")


class Base(DeclarativeBase):
    pass


class Node(Base):
    __tablename__ = "graph_node"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    type: Mapped[str] = mapped_column(String(24), index=True)
    ts: Mapped[float] = mapped_column(Float, index=True)
    payload: Mapped[dict] = mapped_column(JsonCol)
    created_at: Mapped[float] = mapped_column(Float)


class Edge(Base):
    __tablename__ = "graph_edge"
    __table_args__ = (UniqueConstraint("src", "type", "dst", name="uq_edge"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    src: Mapped[str] = mapped_column(String(80), index=True)
    type: Mapped[str] = mapped_column(String(16))
    dst: Mapped[str] = mapped_column(String(80), index=True)
    ts: Mapped[float] = mapped_column(Float)


class Sensor(Base):
    """Registry of physical sensors and the public keys their statements are checked against."""

    __tablename__ = "sensor"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    physical_id: Mapped[str] = mapped_column(String(64))
    sensor_type: Mapped[str] = mapped_column(String(32))
    space: Mapped[str] = mapped_column(String(64), index=True)
    quantity: Mapped[str | None] = mapped_column(String(64), nullable=True)
    unit: Mapped[str | None] = mapped_column(String(16), nullable=True)
    public_key: Mapped[str] = mapped_column(String(64))
    key_id: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(12), default="active")  # active | revoked
    meta: Mapped[dict] = mapped_column(JsonCol, default=dict)
    created_ts: Mapped[float] = mapped_column(Float)
    updated_ts: Mapped[float] = mapped_column(Float)


class EventRow(Base):
    __tablename__ = "event"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    hazard: Mapped[str] = mapped_column(String(32), index=True)
    space: Mapped[str] = mapped_column(String(64))
    camera: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sensor_id: Mapped[str] = mapped_column(String(64))
    origin: Mapped[str] = mapped_column(String(16))
    start_ts: Mapped[float] = mapped_column(Float, index=True)
    end_ts: Mapped[float | None] = mapped_column(Float, nullable=True)
    peak_confidence: Mapped[float] = mapped_column(Float)
    state: Mapped[str] = mapped_column(String(8), default="open")  # open | closed
    mode: Mapped[str] = mapped_column(String(16), default="hysteresis")
    meta: Mapped[dict] = mapped_column(JsonCol, default=dict)


class AlertRow(Base):
    __tablename__ = "alert"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    event_id: Mapped[str] = mapped_column(String(40), unique=True)
    hazard: Mapped[str] = mapped_column(String(32), index=True)
    severity: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(14), index=True, default="active")
    space: Mapped[str] = mapped_column(String(64))
    camera: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sensor_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    origin: Mapped[str] = mapped_column(String(16), default="vision")
    title: Mapped[str] = mapped_column(String(200))
    explanation: Mapped[str] = mapped_column(Text)
    explanation_source: Mapped[str] = mapped_column(String(16), default="template")
    explanation_model: Mapped[str | None] = mapped_column(String(80), nullable=True)
    recommended_actions: Mapped[list] = mapped_column(JsonCol, default=list)
    citations: Mapped[list] = mapped_column(JsonCol, default=list)
    peak_confidence: Mapped[float] = mapped_column(Float, default=0.0)
    start_ts: Mapped[float] = mapped_column(Float)
    created_ts: Mapped[float] = mapped_column(Float, index=True)
    updated_ts: Mapped[float] = mapped_column(Float)
    ack_ts: Mapped[float | None] = mapped_column(Float, nullable=True)
    ack_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resolved_ts: Mapped[float | None] = mapped_column(Float, nullable=True)
    resolved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    disposition: Mapped[str | None] = mapped_column(String(16), nullable=True)  # confirmed | false_alarm | test
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    evidence: Mapped[dict] = mapped_column(JsonCol, default=dict)
    recurrences: Mapped[int] = mapped_column(Integer, default=0)
    meta: Mapped[dict] = mapped_column(JsonCol, default=dict)


class ActionRow(Base):
    """Operational view of a proposed action; the decisions themselves are graph nodes."""

    __tablename__ = "action"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    alert_id: Mapped[str | None] = mapped_column(String(40), index=True, nullable=True)
    event_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    action: Mapped[str] = mapped_column(String(48))
    hazard: Mapped[str] = mapped_column(String(32))
    space: Mapped[str] = mapped_column(String(64))
    proposer: Mapped[str] = mapped_column(String(64))
    impact: Mapped[str | None] = mapped_column(String(12), nullable=True)
    state: Mapped[str] = mapped_column(String(20), index=True)  # allowed | refused | pending_approval | expired | executed
    reason_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    expires_ts: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_ts: Mapped[float] = mapped_column(Float, index=True)
    updated_ts: Mapped[float] = mapped_column(Float)
    last_decision_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    payload: Mapped[dict] = mapped_column(JsonCol, default=dict)


class TelemetryRow(Base):
    __tablename__ = "telemetry_sample"
    __table_args__ = (Index("ix_telemetry_sensor_ts", "sensor_id", "ts"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sensor_id: Mapped[str] = mapped_column(String(64))
    ts: Mapped[float] = mapped_column(Float)
    value: Mapped[float] = mapped_column(Float)


class Heartbeat(Base):
    __tablename__ = "heartbeat"
    service: Mapped[str] = mapped_column(String(48), primary_key=True)
    ts: Mapped[float] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(12))
    detail: Mapped[dict] = mapped_column(JsonCol, default=dict)


class Operator(Base):
    __tablename__ = "operator"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    role: Mapped[str] = mapped_column(String(24))
    salt: Mapped[str] = mapped_column(String(32))
    pin_hash: Mapped[str] = mapped_column(String(64))
    active: Mapped[int] = mapped_column(Integer, default=1)


class Outbox(Base):
    """Store-and-forward queue for the optional shore copy (see ``eris_monitor.sync``).

    One row per record to send. ``id`` is the idempotency key the shore side de-duplicates on: the record's own
    id (decision, approval, new alert), or ``<alert id>:<status>`` for an alert being acknowledged or resolved,
    since one alert produces several records. ``sent_ts`` is NULL until the shore answered 2xx.
    """

    __tablename__ = "outbox"
    __table_args__ = (Index("ix_outbox_sent_created", "sent_ts", "created_ts"),)
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    topic: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JsonCol)
    created_ts: Mapped[float] = mapped_column(Float)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_try_ts: Mapped[float] = mapped_column(Float)
    sent_ts: Mapped[float | None] = mapped_column(Float, nullable=True)


class ActuatorLog(Base):
    __tablename__ = "actuator_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[float] = mapped_column(Float, index=True)
    decision_id: Mapped[str] = mapped_column(String(40), unique=True)
    action_id: Mapped[str] = mapped_column(String(40))
    action: Mapped[str] = mapped_column(String(48))
    space: Mapped[str] = mapped_column(String(64))
    command: Mapped[dict] = mapped_column(JsonCol, default=dict)
    result: Mapped[str] = mapped_column(String(24))


class Passage(Base):
    """One retrievable passage of the procedure library."""

    __tablename__ = "passage"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    hazards: Mapped[list] = mapped_column(JsonCol, default=list)
    source: Mapped[str] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    embedding_model: Mapped[str | None] = mapped_column(String(80), nullable=True)
    sha256: Mapped[str] = mapped_column(String(64))


class KV(Base):
    __tablename__ = "kv"
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[dict] = mapped_column(JsonCol)
    updated_ts: Mapped[float] = mapped_column(Float)


class Audit(Base):
    """Who did what at the console (acknowledge, resolve, silence, model changes)."""

    __tablename__ = "audit"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[float] = mapped_column(Float, index=True)
    actor: Mapped[str] = mapped_column(String(64))
    verb: Mapped[str] = mapped_column(String(40))
    target: Mapped[str] = mapped_column(String(80))
    detail: Mapped[dict] = mapped_column(JsonCol, default=dict)


APPEND_ONLY_TABLES = ("graph_node", "graph_edge")
