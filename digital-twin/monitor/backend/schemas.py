import json
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator

Severity = Literal["low", "medium", "high", "critical"]
AlertStatus = Literal["active", "acknowledged", "resolved"]


class AlertBase(BaseModel):
    camera_id: str
    anomaly_type: str
    severity: Severity
    confidence: float
    status: AlertStatus
    explanation: str
    recommended_action: str


class AlertCreate(AlertBase):
    pass


class AlertRead(AlertBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime
    updated_at: datetime
    source: str | None = None
    zone: str | None = None
    video_filename: str | None = None
    start_s: float | None = None
    end_s: float | None = None
    frame_index: int | None = None
    bbox: list[int] | None = None
    evidence_url: str | None = None
    llm_status: str | None = None
    llm_provider: str | None = None
    llm_model: str | None = None
    llm_verdict: str | None = None
    llm_latency_ms: float | None = None

    @field_validator("bbox", mode="before")
    @classmethod
    def _parse_bbox(cls, value):
        if isinstance(value, str):
            try:
                return json.loads(value)
            except ValueError:
                return None
        return value


class SimulateDetectionRequest(BaseModel):
    camera_id: str
    anomaly_type: str
    confidence: float


class HealthResponse(BaseModel):
    status: str
