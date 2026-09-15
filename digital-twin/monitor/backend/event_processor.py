"""Detection -> severity -> alert row, then AI analysis in the background."""

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sqlalchemy.orm import Session

from database import SessionLocal
from llm_service import analyze_alert
from models import Alert

log = logging.getLogger("event_processor")

SEVERITY_ORDER = {"LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}
EVIDENCE_DIR = Path(__file__).resolve().parent / "evidence"

# Minimum severity per type once the detector is reasonably sure.
TYPE_FLOORS = {
    "fire": (0.60, "CRITICAL"),
    "smoke": (0.70, "HIGH"),
    "overheating": (0.75, "HIGH"),
    "leak": (0.60, "MEDIUM"),
    "abnormal_motion": (0.60, "MEDIUM"),
    "person": (0.60, "MEDIUM"),
}

ZONE_KEYWORDS = [
    ("bilge", "bilge"), ("engine", "engine_room"), ("thermal", "engine_room"),
    ("aft", "aft_deck"), ("swim", "aft_deck"), ("fore", "fore_deck"), ("bow", "fore_deck"),
    ("salon", "salon"), ("saloon", "salon"), ("bridge", "bridge"), ("helm", "bridge"),
]

_enrichment_pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="ai-analyst")


def infer_zone(*names: str) -> str | None:
    joined = " ".join(n.lower() for n in names if n)
    for keyword, zone in ZONE_KEYWORDS:
        if keyword in joined:
            return zone
    return None


def _base_severity_from_confidence(confidence: float) -> str:
    if confidence < 0.60:
        return "LOW"
    if confidence < 0.75:
        return "MEDIUM"
    if confidence < 0.90:
        return "HIGH"
    return "CRITICAL"


def _max_severity(current: str, minimum: str) -> str:
    return current if SEVERITY_ORDER[current] >= SEVERITY_ORDER[minimum] else minimum


def classify_severity(anomaly_type: str, confidence: float) -> str:
    severity = _base_severity_from_confidence(confidence)
    floor = TYPE_FLOORS.get(anomaly_type.lower())
    if floor and confidence >= floor[0]:
        severity = _max_severity(severity, floor[1])
    return severity


def create_alert(db: Session, camera_id: str, anomaly_type: str, confidence: float, *,
                 source: str = "simulation", zone: str | None = None, video_filename: str | None = None,
                 start_s: float | None = None, end_s: float | None = None, frame_index: int | None = None,
                 bbox=None, evidence_path: str | None = None, analyze: bool = True) -> Alert:
    """Save the alert immediately (the crew sees it at once), then let the AI analyst enrich it."""
    severity = classify_severity(anomaly_type, confidence)
    evidence_url = f"/evidence/{Path(evidence_path).name}" if evidence_path else None
    alert = Alert(
        camera_id=camera_id,
        anomaly_type=anomaly_type,
        severity=severity.lower(),
        confidence=round(float(confidence), 2),
        status="active",
        explanation="AI analyst reviewing the evidence…",
        recommended_action="",
        source=source,
        zone=zone or infer_zone(camera_id, video_filename or ""),
        video_filename=video_filename,
        start_s=start_s,
        end_s=end_s,
        frame_index=frame_index,
        bbox=json.dumps(list(bbox)) if bbox else None,
        evidence_url=evidence_url,
        llm_status="pending",
    )
    db.add(alert)
    db.commit()
    db.refresh(alert)
    if analyze:
        _enrichment_pool.submit(enrich_alert, alert.id)
    return alert


def enrich_alert(alert_id: int):
    db = SessionLocal()
    try:
        alert = db.get(Alert, alert_id)
        if alert is None:
            return
        evidence_path = str(EVIDENCE_DIR / Path(alert.evidence_url).name) if alert.evidence_url else None
        result = analyze_alert(
            anomaly_type=alert.anomaly_type,
            severity=alert.severity,
            confidence=alert.confidence,
            camera_id=alert.camera_id,
            zone=alert.zone,
            evidence_path=evidence_path,
            context={
                "source": alert.source, "video_filename": alert.video_filename,
                "start_s": alert.start_s, "end_s": alert.end_s,
                "bbox": json.loads(alert.bbox) if alert.bbox else None,
            },
        )
        alert.explanation = result["explanation"] or alert.explanation
        alert.recommended_action = result["recommended_action"]
        alert.llm_status = result["status"]
        alert.llm_provider = result["provider"]
        alert.llm_model = result["model"]
        alert.llm_verdict = result["verdict"]
        alert.llm_latency_ms = result["latency_ms"]
        db.commit()
    except Exception:  # never let analysis failure lose the alert itself
        log.exception("AI enrichment failed for alert %s", alert_id)
        db.rollback()
        alert = db.get(Alert, alert_id)
        if alert is not None:
            alert.llm_status = "error"
            db.commit()
    finally:
        db.close()


def process_detection(db: Session, camera_id: str, anomaly_type: str, confidence: float) -> Alert:
    """Semester-1 entry point (drill buttons). Kept for compatibility."""
    return create_alert(db, camera_id, anomaly_type, confidence, source="simulation")
