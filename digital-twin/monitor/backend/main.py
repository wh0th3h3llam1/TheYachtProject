import json
import re
import shutil
import uuid
from pathlib import Path

import cv2
from fastapi import Depends, FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func
from sqlalchemy.orm import Session

import models
from database import ensure_schema, get_db
from event_processor import EVIDENCE_DIR, create_alert
from live import camera_for, mjpeg_frames, status_for
from llm_service import provider_status
from schemas import AlertRead, SimulateDetectionRequest
from vision.pipeline import FramePipeline, analyze_video
from vision.trained import model_info

ensure_schema()

BACKEND_DIR = Path(__file__).resolve().parent
REPO_ROOT = BACKEND_DIR.parents[1]
SAMPLE_VIDEOS_DIR = BACKEND_DIR / "sample_videos"
SAMPLE_VIDEOS_DIR.mkdir(exist_ok=True)
EVIDENCE_DIR.mkdir(exist_ok=True)
VIDEO_EXTENSIONS = {".mp4", ".avi", ".mov", ".mkv", ".webm"}

DETECTORS = FramePipeline(kind="rgb").detector_info()

app = FastAPI(title="Yacht Safety & Surveillance API", version="2.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # prototype only: lock this down before any real deployment
    allow_methods=["*"],
    allow_headers=["*"],
)
app.mount("/evidence", StaticFiles(directory=EVIDENCE_DIR), name="evidence")


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _sample_path(filename: str) -> Path:
    path = (SAMPLE_VIDEOS_DIR / Path(filename).name).resolve()
    if path.parent != SAMPLE_VIDEOS_DIR.resolve() or not path.is_file():
        raise HTTPException(status_code=404, detail=f"Video '{filename}' not found in sample_videos")
    return path


def _get_alert(db: Session, alert_id: int) -> models.Alert:
    alert = db.get(models.Alert, alert_id)
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")
    return alert


def _run_analysis(db: Session, path: Path) -> dict:
    camera_id, zone, kind = camera_for(path.name)
    result = analyze_video(path, camera_id=camera_id, kind=kind, save_evidence=True, evidence_dir=EVIDENCE_DIR)
    alert_ids = []
    for event in result["events"]:
        alert = create_alert(
            db, camera_id, event["event_type"], event["confidence"], source="video", zone=zone,
            video_filename=path.name, start_s=event["start_s"], end_s=event["end_s"],
            frame_index=event["peak_frame"], bbox=event["bbox"], evidence_path=event["evidence_path"],
        )
        event["evidence_url"] = alert.evidence_url
        event.pop("evidence_path", None)
        alert_ids.append(alert.id)
    result.update({"alerts_created": len(alert_ids), "alert_ids": alert_ids, "zone": zone})
    return result


@app.get("/health")
def health_check():
    return {"status": "ok", "version": "2.0", "llm": provider_status(), "detectors": DETECTORS}


@app.get("/alerts", response_model=list[AlertRead])
def list_alerts(status: str | None = None, limit: int = 200, db: Session = Depends(get_db)):
    query = db.query(models.Alert)
    if status:
        query = query.filter(models.Alert.status == status)
    return query.order_by(models.Alert.created_at.desc()).limit(min(limit, 1000)).all()


@app.get("/alerts/{alert_id}", response_model=AlertRead)
def get_alert(alert_id: int, db: Session = Depends(get_db)):
    return _get_alert(db, alert_id)


@app.put("/alerts/{alert_id}/acknowledge", response_model=AlertRead)
def acknowledge_alert(alert_id: int, db: Session = Depends(get_db)):
    alert = _get_alert(db, alert_id)
    alert.status = "acknowledged"
    db.commit()
    db.refresh(alert)
    return alert


@app.put("/alerts/{alert_id}/resolve", response_model=AlertRead)
def resolve_alert(alert_id: int, db: Session = Depends(get_db)):
    alert = _get_alert(db, alert_id)
    alert.status = "resolved"
    db.commit()
    db.refresh(alert)
    return alert


@app.post("/simulate-detection", response_model=AlertRead)
def simulate_detection(payload: SimulateDetectionRequest, db: Session = Depends(get_db)):
    return create_alert(db, payload.camera_id, payload.anomaly_type, payload.confidence, source="simulation")


@app.post("/process-video")
def process_video(file: UploadFile = File(...), db: Session = Depends(get_db)):
    name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(file.filename or "upload.mp4").name)
    if Path(name).suffix.lower() not in VIDEO_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Upload a video file (.mp4, .avi, .mov, .mkv, .webm)")
    saved_path = SAMPLE_VIDEOS_DIR / f"upload_{uuid.uuid4().hex[:8]}_{name}"
    with saved_path.open("wb") as buffer:
        shutil.copyfileobj(file.file, buffer)
    file.file.close()
    try:
        return _run_analysis(db, saved_path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/videos")
def list_videos():
    videos = []
    for path in sorted(SAMPLE_VIDEOS_DIR.iterdir()):
        if path.suffix.lower() not in VIDEO_EXTENSIONS:
            continue
        capture = cv2.VideoCapture(str(path))
        fps = capture.get(cv2.CAP_PROP_FPS) or 0.0
        frames = capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0
        width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
        capture.release()
        camera_id, zone, kind = camera_for(path.name)
        videos.append({
            "filename": path.name, "size_bytes": path.stat().st_size,
            "duration_s": round(frames / fps, 2) if fps else None, "fps": round(fps, 2),
            "width": width, "height": height, "kind": kind, "zone": zone, "camera_id": camera_id,
        })
    return videos


@app.post("/videos/{filename}/analyze")
def analyze_sample(filename: str, db: Session = Depends(get_db)):
    return _run_analysis(db, _sample_path(filename))


@app.get("/stream/{filename}")
def stream(filename: str):
    path = _sample_path(filename)
    return StreamingResponse(mjpeg_frames(path), media_type="multipart/x-mixed-replace; boundary=frame")


@app.get("/stream/{filename}/status")
def stream_status(filename: str):
    return status_for(Path(filename).name)


@app.get("/stats")
def stats(db: Session = Depends(get_db)):
    def grouped(column):
        return {k or "unknown": v for k, v in db.query(column, func.count()).group_by(column).all()}

    llm = grouped(models.Alert.llm_status)
    avg_latency = db.query(func.avg(models.Alert.llm_latency_ms)).filter(models.Alert.llm_status == "done").scalar()
    return {
        "total": db.query(func.count(models.Alert.id)).scalar(),
        "by_status": grouped(models.Alert.status),
        "by_severity": grouped(models.Alert.severity),
        "by_type": grouped(models.Alert.anomaly_type),
        "by_source": grouped(models.Alert.source),
        "llm": {
            "done": llm.get("done", 0), "fallback": llm.get("fallback", 0),
            "pending": llm.get("pending", 0), "error": llm.get("error", 0),
            "avg_latency_ms": round(avg_latency, 1) if avg_latency else None,
        },
    }


@app.get("/datasets")
def datasets():
    return _read_json(REPO_ROOT / "datasets" / "catalog" / "catalog.json", {"datasets": []})


@app.get("/knowledge")
def knowledge():
    return _read_json(REPO_ROOT / "datasets" / "knowledge" / "yacht_safety_procedures.json", {"procedures": []})


@app.get("/benchmark")
def benchmark():
    return _read_json(REPO_ROOT / "datasets" / "synthetic" / "results.json", {})


@app.get("/models")
def models_info():
    """The trained fire/smoke model, if one has been exported to backend/models/."""
    return {"trained": model_info()}


@app.get("/evaluations")
def evaluations():
    """Headline numbers from every evaluation we have run."""
    vlm = _read_json(REPO_ROOT / "datasets" / "eval" / "vlm_results.json", {})
    synthetic = _read_json(REPO_ROOT / "datasets" / "synthetic" / "results.json", {})
    trained = model_info()
    return {
        "synthetic_benchmark": synthetic.get("summary"),
        "trained_model": (trained or {}).get("test"),
        "ai_analyst": vlm.get("summary"),
    }
