"""Message contracts shared by every service.

Everything on the bus is a JSON object with the same envelope: ``id``, ``type``, ``source``,
``ts`` (epoch seconds, UTC) and ``schema_version``. Times are numbers on the wire and ISO 8601
with a ``Z`` suffix at the API, so nothing is ever a naive local timestamp.

A *statement* is a claim made by exactly one physical sensor and signed with that sensor's
Ed25519 key. Detections and telemetry samples are both statements; they are the only things
the governor accepts as evidence.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

SCHEMA_VERSION = "1.0"

VISION_HAZARDS = ("fire", "smoke", "leak", "overheating", "abnormal_motion")
CAMERA_FAULTS = ("camera_loss", "camera_frozen", "camera_dark")
TELEMETRY_HAZARDS = ("overheating", "leak", "low_oil_pressure", "smoke", "abnormal_motion", "sensor_fault",
                     "telemetry_anomaly")
HAZARDS = tuple(dict.fromkeys(VISION_HAZARDS + CAMERA_FAULTS + TELEMETRY_HAZARDS + ("security",)))
SEVERITIES = ("low", "medium", "high", "critical")
ALERT_STATUSES = ("active", "acknowledged", "resolved")
IMPACT_LEVELS = ("advisory", "notify", "intervene", "critical")

# Topics (MQTT syntax). {x} is filled in by the publisher; subscribers use + and #.
T_DETECTIONS = "perception/{camera}/detections"
T_TELEMETRY = "telemetry/{sensor}"
T_EVENT_CONFIRMED = "events/confirmed"
T_EVENT_SUSTAINED = "events/sustained"
T_EVENT_CLOSED = "events/closed"
T_ALERT_NEW = "alerts/new"
T_ALERT_UPDATED = "alerts/updated"
T_EXPLANATION = "explanations/new"
T_ACTION_PROPOSED = "actions/proposed"
T_DECISION = "governor/decisions"
T_APPROVAL = "governor/approvals"
T_ACTUATOR = "actuators/commands"
T_EVIDENCE = "evidence/ready"
T_HEARTBEAT = "health/heartbeat/{service}"
T_CAMERA_HEALTH = "health/camera/{camera}"
T_SYSTEM = "health/system"


class Envelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    type: str
    source: str
    ts: float
    schema_version: str = SCHEMA_VERSION


class DetectionStatement(Envelope):
    """One detector's claim about one frame from one camera."""

    type: Literal["statement.detection"] = "statement.detection"
    sensor_id: str
    space: str
    detector: str
    detector_version: str
    cls: str
    confidence: float = Field(ge=0.0, le=1.0)
    bbox: list[float] | None = None  # x, y, w, h as fractions of the frame
    frame_index: int = Field(ge=0)
    derived: bool = False
    note: str | None = None
    key_id: str | None = None
    sig: str | None = None

    @field_validator("bbox")
    @classmethod
    def _bbox(cls, v):
        if v is not None and (len(v) != 4 or any(not (-0.001 <= x <= 1.001) for x in v)):
            raise ValueError("bbox must be four fractions in [0, 1]")
        return v


class SampleStatement(Envelope):
    """One reading from one telemetry sensor."""

    type: Literal["statement.sample"] = "statement.sample"
    sensor_id: str
    space: str
    quantity: str
    value: float
    unit: str
    baseline: float | None = None
    derived: bool = False
    key_id: str | None = None
    sig: str | None = None


class FrameDetections(Envelope):
    """Published once per processed frame, even when nothing was detected, so that the
    event processor can count quiet time as well as active time."""

    type: Literal["perception.frame"] = "perception.frame"
    camera: str
    space: str
    frame_index: int
    statements: list[dict[str, Any]] = Field(default_factory=list)
    captured_ts: float | None = None  # when the frame left the camera (for latency accounting)
    inference_ms: float | None = None
    person_present: bool = False


class ConfirmedEvent(Envelope):
    type: Literal["event.confirmed"] = "event.confirmed"
    hazard: str
    space: str
    camera: str | None = None
    sensor_id: str
    origin: Literal["vision", "telemetry", "camera_health", "security"] = "vision"
    start_ts: float
    end_ts: float | None = None
    peak_confidence: float = Field(ge=0.0, le=1.0)
    peak_statement_id: str | None = None
    statement_ids: list[str] = Field(default_factory=list)
    statements: list[dict[str, Any]] = Field(default_factory=list)
    mode: str = "hysteresis"
    detectors: list[str] = Field(default_factory=list)
    within_cooldown_of: str | None = None
    note: str | None = None
    first_frame_ts: float | None = None


class Alert(Envelope):
    type: Literal["alert"] = "alert"
    event_id: str
    hazard: str
    severity: Literal["low", "medium", "high", "critical"]
    status: Literal["active", "acknowledged", "resolved"] = "active"
    space: str
    camera: str | None = None
    sensor_id: str | None = None
    origin: str = "vision"
    title: str
    explanation: str
    explanation_source: Literal["cloud", "local model", "template"] = "template"
    recommended_actions: list[str] = Field(default_factory=list)
    peak_confidence: float = 0.0
    start_ts: float
    storage_ok: bool = True
    recurrences: int = 0


class ProposedAction(Envelope):
    """A request to do something. Who asks does not matter; the governor decides."""

    type: Literal["action.proposed"] = "action.proposed"
    action: str
    hazard: str
    space: str
    alert_id: str | None = None
    event_id: str | None = None
    proposer: str  # rule | llm:cloud | llm:local | operator:<id>
    claimed_impact: str | None = None  # what the proposer says; never trusted
    cited_evidence: list[str] = Field(default_factory=list)
    rationale: str = ""
    explanation_id: str | None = None


class Approval(Envelope):
    type: Literal["approval"] = "approval"
    action_id: str
    operator: str
    kind: Literal["approve", "confirm", "reject"]


class Decision(Envelope):
    type: Literal["decision"] = "decision"
    action_id: str
    action: str
    outcome: Literal["allow", "hold", "refuse"]
    impact: str | None = None
    reason_code: str
    reason: str
    hazard: str | None = None
    space: str | None = None
    alert_id: str | None = None
    witnesses: list[dict[str, Any]] = Field(default_factory=list)
    rejected: list[dict[str, Any]] = Field(default_factory=list)
    required: dict[str, Any] = Field(default_factory=dict)
    independent_witnesses: int = 0
    fallback_action: str | None = None
    approvals: list[str] = Field(default_factory=list)
    expires_ts: float | None = None
    security_flags: list[str] = Field(default_factory=list)
    policy_version: str = ""
    key_id: str | None = None
    sig: str | None = None


def topic(template: str, **kw: str) -> str:
    return template.format(**kw)
