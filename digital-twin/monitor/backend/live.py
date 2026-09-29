"""Live MJPEG stream: loops a camera clip, runs the detectors per frame, raises alerts."""

import threading
import time
import uuid
from pathlib import Path

import cv2

from database import SessionLocal
from event_processor import EVIDENCE_DIR, create_alert, infer_zone
from vision.detectors import EVENT_TYPES
from vision.pipeline import FramePipeline, infer_kind

MAX_STREAM_FPS = 15.0
ALERT_COOLDOWN_S = 90  # one alert per camera and type per 90 s, so a looping clip doesn't flood the list

_status: dict[str, dict] = {}
_last_alert: dict[tuple[str, str], float] = {}
_lock = threading.Lock()


def camera_for(filename: str) -> tuple[str, str, str]:
    kind = infer_kind(filename)
    zone = infer_zone(filename) or "engine_room"
    camera_id = f"{zone}_{'thermal' if kind == 'thermal' else 'cam'}_1"
    return camera_id, zone, kind


def status_for(filename: str) -> dict:
    with _lock:
        return _status.get(filename) or {
            "filename": filename, "frame": None, "t": None, "fps": None,
            "scores": {t: 0.0 for t in EVENT_TYPES}, "active": [], "live": False,
        }


def _raise_alert(event, camera_id: str, zone: str, filename: str):
    key = (camera_id, event.event_type)
    now = time.monotonic()
    with _lock:
        if now - _last_alert.get(key, -1e9) < ALERT_COOLDOWN_S:
            return
        _last_alert[key] = now
    evidence_path = None
    if event.snapshot is not None:
        EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
        evidence_path = EVIDENCE_DIR / f"live_{event.event_type}_{uuid.uuid4().hex[:12]}.jpg"
        cv2.imwrite(str(evidence_path), event.snapshot, [cv2.IMWRITE_JPEG_QUALITY, 85])
    db = SessionLocal()
    try:
        create_alert(
            db, camera_id, event.event_type, event.confidence, source="live", zone=zone,
            video_filename=filename, start_s=round(event.start_s, 2), frame_index=event.peak_frame,
            bbox=event.bbox, evidence_path=str(evidence_path) if evidence_path else None,
        )
    finally:
        db.close()


def mjpeg_frames(path: Path):
    camera_id, zone, kind = camera_for(path.name)
    while True:
        capture = cv2.VideoCapture(str(path))
        if not capture.isOpened():
            return
        fps = capture.get(cv2.CAP_PROP_FPS) or MAX_STREAM_FPS
        frame_period = 1.0 / min(fps, MAX_STREAM_FPS)
        pipeline = FramePipeline(kind=kind, fps=fps)
        index = 0
        while True:
            tick = time.perf_counter()
            ok, frame = capture.read()
            if not ok:
                break
            result = pipeline.process(frame, index, annotate=True)
            with _lock:
                _status[path.name] = {
                    "filename": path.name, "frame": index, "t": result["t"], "fps": round(fps, 2),
                    "scores": result["scores"], "active": result["active"], "live": True,
                    "camera_id": camera_id, "zone": zone,
                }
            for event in result["started"]:
                _raise_alert(event, camera_id, zone, path.name)
            encoded, jpeg = cv2.imencode(".jpg", result["annotated"], [cv2.IMWRITE_JPEG_QUALITY, 75])
            if encoded:
                yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpeg.tobytes() + b"\r\n"
            index += 1
            remaining = frame_period - (time.perf_counter() - tick)
            if remaining > 0:
                time.sleep(remaining)
        capture.release()
