from datetime import datetime

from sqlalchemy import Column, DateTime, Float, Integer, String, Text

from database import Base


class Alert(Base):
    __tablename__ = "alerts"

    id = Column(Integer, primary_key=True, index=True)
    camera_id = Column(String(100), nullable=False, index=True)
    anomaly_type = Column(String(100), nullable=False, index=True)
    severity = Column(String(20), nullable=False)
    confidence = Column(Float, nullable=False)
    status = Column(String(20), nullable=False, default="active")
    explanation = Column(Text, nullable=False)
    recommended_action = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )

    # v2: where the alert came from and what the AI analyst said about it.
    source = Column(String(20))  # simulation | video | live
    zone = Column(String(40))
    video_filename = Column(String(255))
    start_s = Column(Float)
    end_s = Column(Float)
    frame_index = Column(Integer)
    bbox = Column(Text)  # JSON [x, y, w, h]
    evidence_url = Column(String(255))
    llm_status = Column(String(20))  # pending | done | fallback | error
    llm_provider = Column(String(40))
    llm_model = Column(String(80))
    llm_verdict = Column(String(40))
    llm_latency_ms = Column(Float)
