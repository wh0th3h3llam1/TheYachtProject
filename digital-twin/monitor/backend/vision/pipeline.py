"""Frame pipeline: detectors -> per-type event tracking -> annotated evidence.

`FramePipeline` is stateful and processes one frame at a time (used by the live
MJPEG stream). `analyze_video` runs it over a whole file (used by forensics,
the upload endpoint and the evaluation harness).
"""

import os
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from vision.detectors import (
    EVENT_TYPES,
    WARMUP_FRAMES,
    FireDetector,
    FrameContext,
    LeakDetector,
    MotionDetector,
    PersonDetector,
    SmokeDetector,
    ThermalHotspotDetector,
    ramp,
)
from vision.trained import TrainedFireSmokeDetector, motion_inside

PROCESS_WIDTH = 640

# Per-type hysteresis: (on threshold, off threshold, frames above "on" to start, frames below "off" to end)
TRACKER_SETTINGS = {
    "smoke": (0.45, 0.2, 4, 8),
    "fire": (0.45, 0.2, 3, 8),
    "leak": (0.5, 0.25, 4, 10),
    "overheating": (0.5, 0.25, 3, 8),
    # Generic motion waits longer so a specific detector (smoke, fire, person) can explain it first.
    "abnormal_motion": (0.5, 0.2, 10, 8),
    "person": (0.5, 0.25, 2, 8),
}

COLORS = {  # BGR
    "smoke": (200, 200, 200),
    "fire": (0, 90, 255),
    "leak": (255, 160, 40),
    "overheating": (0, 0, 255),
    "abnormal_motion": (0, 220, 255),
    "person": (120, 255, 120),
}

LABELS = {
    "smoke": "SMOKE",
    "fire": "FIRE",
    "leak": "LEAK",
    "overheating": "OVERHEAT",
    "abnormal_motion": "MOTION",
    "person": "PERSON",
}


def _overlap(box_a, box_b) -> float:
    """Fraction of box_a's area that lies inside box_b."""
    if box_a is None or box_b is None:
        return 0.0
    ax, ay, aw, ah = box_a
    bx, by, bw, bh = box_b
    ix = max(0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0, min(ay + ah, by + bh) - max(ay, by))
    return (ix * iy) / max(aw * ah, 1)


def infer_kind(filename: str) -> str:
    return "thermal" if "thermal" in filename.lower() else "rgb"


def score_to_confidence(peak: float) -> float:
    return round(0.5 + 0.49 * max(0.0, min(1.0, peak)), 2)


@dataclass
class Event:
    event_type: str
    start_frame: int
    start_s: float
    end_frame: int = -1
    end_s: float = 0.0
    peak_frame: int = 0
    peak_score: float = 0.0
    bbox: tuple | None = None
    snapshot: np.ndarray | None = field(default=None, repr=False)

    @property
    def confidence(self) -> float:
        return score_to_confidence(self.peak_score)


class EventTracker:
    """Turns a noisy per-frame score into discrete events with hysteresis."""

    def __init__(self, event_type: str):
        self.event_type = event_type
        self.on, self.off, self.min_on, self.min_off = TRACKER_SETTINGS[event_type]
        self.above = 0
        self.below = 0
        self.first_above = None
        self.last_above = None
        self.current: Event | None = None

    def update(self, frame: int, t: float, score: float, bbox, snapshot_fn):
        """Returns ("started", event), ("ended", event) or None."""
        if self.current is None:
            if score >= self.on:
                if self.above == 0:
                    self.first_above = (frame, t)
                self.above += 1
                if self.above >= self.min_on:
                    start_frame, start_s = self.first_above
                    self.current = Event(self.event_type, start_frame, start_s)
                    self._update_peak(frame, score, bbox, snapshot_fn)
                    self.last_above = (frame, t)
                    self.below = 0
                    return ("started", self.current)
            else:
                self.above = 0
            return None

        if score >= self.off:
            self.below = 0
            self.last_above = (frame, t)
            # ">=": among equal scores keep the latest frame, where the incident is most developed.
            if score >= self.current.peak_score:
                self._update_peak(frame, score, bbox, snapshot_fn)
            return None

        self.below += 1
        if self.below >= self.min_off:
            return ("ended", self._close())
        return None

    def finish(self):
        if self.current is not None:
            return self._close()
        return None

    def _update_peak(self, frame, score, bbox, snapshot_fn):
        self.current.peak_frame = frame
        self.current.peak_score = score
        if bbox is not None:
            self.current.bbox = bbox
        self.current.snapshot = snapshot_fn()

    def _close(self) -> Event:
        event = self.current
        event.end_frame, event.end_s = self.last_above
        self.current = None
        self.above = 0
        self.below = 0
        return event


class FramePipeline:
    def __init__(self, kind: str = "rgb", fps: float = 15.0, enable_person: bool = True, enable_trained: bool | None = None):
        if enable_trained is None:  # YACHT_DISABLE_TRAINED=1 runs classical-only, for A/B comparisons
            enable_trained = os.getenv("YACHT_DISABLE_TRAINED") != "1"
        self.kind = kind
        self.fps = fps if fps and fps > 0 else 15.0
        self.motion = MotionDetector()
        self.smoke = SmokeDetector()
        self.fire = FireDetector()
        self.leak = LeakDetector()
        self.thermal = ThermalHotspotDetector(enabled=(kind == "thermal"))
        self.person = PersonDetector(enabled=(enable_person and kind == "rgb"))
        self.trained = TrainedFireSmokeDetector() if (enable_trained and kind == "rgb") else None
        self.model_scores = {"fire": 0.0, "smoke": 0.0}
        self.trackers = {t: EventTracker(t) for t in EVENT_TYPES}
        self.frames_seen = 0
        self.scale = 1.0

    def detector_info(self):
        return [
            {"name": self.motion.name, "event_type": "abnormal_motion", "method": "classical-cv", "input": "rgb/thermal"},
            {"name": self.smoke.name, "event_type": "smoke", "method": "heuristic", "input": "rgb"},
            {"name": self.fire.name, "event_type": "fire", "method": "heuristic", "input": "rgb"},
            {"name": self.leak.name, "event_type": "leak", "method": "heuristic", "input": "rgb"},
            {"name": self.thermal.name, "event_type": "overheating", "method": "heuristic", "input": "thermal"},
            {"name": self.person.name, "event_type": "person", "method": "classical-cv (HOG+SVM)", "input": "rgb",
             "available": self.person.available or self.kind != "rgb"},
        ] + ([{"name": TrainedFireSmokeDetector.name, "event_type": "fire+smoke", "method": "trained model (YOLO, ONNX)",
               "input": "rgb", "available": True}] if self.trained is not None and self.trained.available else [])

    def _prepare(self, frame_bgr: np.ndarray) -> FrameContext:
        h, w = frame_bgr.shape[:2]
        if w > PROCESS_WIDTH:
            self.scale = PROCESS_WIDTH / w
            small = cv2.resize(frame_bgr, (PROCESS_WIDTH, int(round(h * self.scale))), interpolation=cv2.INTER_AREA)
        else:
            self.scale = 1.0
            small = frame_bgr
        small = cv2.GaussianBlur(small, (3, 3), 0)
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
        gradient = cv2.magnitude(gx, gy)
        motion_mask, motion_ratio = self.motion.mask(small)
        background = self.motion.subtractor.getBackgroundImage()
        if background is None or background.shape != small.shape:
            background = small
        background_hsv = cv2.cvtColor(background, cv2.COLOR_BGR2HSV)
        warming = self.frames_seen < WARMUP_FRAMES
        return FrameContext(
            bgr=small, hsv=hsv, background_hsv=background_hsv, gray=gray, gradient=gradient,
            motion_mask=motion_mask, motion_ratio=motion_ratio,
            global_change=(not warming and motion_ratio > 0.5),
            warming_up=warming,
        )

    def _to_original(self, box):
        if box is None:
            return None
        s = self.scale or 1.0
        return [int(round(v / s)) for v in box]

    def process(self, frame_bgr: np.ndarray, frame_index: int, annotate: bool = False):
        ctx = self._prepare(frame_bgr)
        t = frame_index / self.fps

        scores, boxes = {}, {}
        if self.kind == "thermal":
            # A thermal image is greyscale brightness = temperature; colour-based detectors don't apply.
            for event_type in ("smoke", "fire", "leak", "person"):
                scores[event_type], boxes[event_type] = 0.0, None
            self.smoke.last_mask = self.fire.last_mask = None
        else:
            scores["smoke"], boxes["smoke"] = self.smoke.score(ctx)
            scores["fire"], boxes["fire"] = self.fire.score(ctx)
            scores["leak"], boxes["leak"] = self.leak.score(ctx)
            scores["person"], boxes["person"] = self.person.score(ctx)
            if self.trained is not None and self.trained.available and not ctx.warming_up and not ctx.global_change:
                for name, (conf, box) in self.trained.detect(ctx.bgr).items():
                    # Only trust a model box where something is actually moving.
                    gate = ramp(motion_inside(ctx.motion_mask, box), 0.01, 0.05)
                    model_score = ramp(conf, 0.3, 0.7) * gate
                    self.model_scores[name] = round(model_score, 3)
                    if model_score > scores[name]:
                        scores[name], boxes[name] = model_score, box
        scores["overheating"], boxes["overheating"] = self.thermal.score(ctx)
        # HOG can mistake a tall smoke plume for a standing person; distrust person boxes inside smoke.
        if scores["smoke"] >= 0.3 and _overlap(boxes["person"], boxes["smoke"]) > 0.3:
            scores["person"] *= 0.3
        explained = cv2.bitwise_or(
            self.smoke.last_mask if self.smoke.last_mask is not None else np.zeros_like(ctx.motion_mask),
            cv2.dilate(self.fire.last_mask, np.ones((9, 9), np.uint8)) if self.fire.last_mask is not None else np.zeros_like(ctx.motion_mask),
        )
        scores["abnormal_motion"], boxes["abnormal_motion"] = self.motion.score(ctx, explained)
        # Motion that a more specific detector already explains should not raise a second alarm.
        if max(scores["smoke"], scores["fire"], scores["overheating"]) >= 0.25:
            scores["abnormal_motion"] *= 0.3
        if scores["person"] >= 0.5:
            scores["abnormal_motion"] *= 0.5

        boxes_orig = {k: self._to_original(v) for k, v in boxes.items()}
        annotated = self.annotate(frame_bgr, frame_index, t, scores, boxes_orig) if annotate else None

        def snapshot():
            return annotated.copy() if annotated is not None else self.annotate(frame_bgr, frame_index, t, scores, boxes_orig)

        started, ended = [], []
        for event_type, tracker in self.trackers.items():
            change = tracker.update(frame_index, t, scores[event_type], boxes_orig[event_type], snapshot)
            if change and change[0] == "started":
                started.append(change[1])
            elif change and change[0] == "ended":
                ended.append(change[1])

        self.frames_seen += 1
        return {
            "frame": frame_index, "t": round(t, 3),
            "scores": {k: round(float(v), 3) for k, v in scores.items()},
            "boxes": boxes_orig, "started": started, "ended": ended,
            "active": [k for k, tr in self.trackers.items() if tr.current is not None],
            "annotated": annotated,
        }

    def finish(self):
        return [ev for ev in (tr.finish() for tr in self.trackers.values()) if ev is not None]

    def annotate(self, frame_bgr, frame_index, t, scores, boxes):
        out = frame_bgr.copy()
        h, w = out.shape[:2]
        thickness = max(2, w // 320)
        font_scale = max(0.45, w / 1400)
        for event_type, box in boxes.items():
            # Only draw what is close to raising an alarm; weak scores just add clutter.
            if box is None or scores.get(event_type, 0) < 0.45:
                continue
            x, y, bw, bh = box
            color = COLORS[event_type]
            cv2.rectangle(out, (x, y), (x + bw, y + bh), color, thickness)
            label = f"{LABELS[event_type]} {scores[event_type]:.2f}"
            (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, font_scale, 1)
            cv2.rectangle(out, (x, max(0, y - th - 8)), (x + tw + 8, y), color, -1)
            cv2.putText(out, label, (x + 4, max(th, y - 5)), cv2.FONT_HERSHEY_SIMPLEX, font_scale, (15, 15, 15), 1, cv2.LINE_AA)
        # HUD: time + detector meters along the bottom.
        bar_h = int(22 * max(1.0, w / 900))
        overlay = out.copy()
        cv2.rectangle(overlay, (0, h - bar_h), (w, h), (12, 18, 24), -1)
        cv2.addWeighted(overlay, 0.75, out, 0.25, 0, out)
        cv2.putText(out, f"t={t:5.1f}s  f={frame_index}", (8, h - bar_h // 3), cv2.FONT_HERSHEY_SIMPLEX, font_scale * 0.9, (220, 230, 235), 1, cv2.LINE_AA)
        slot_w = (w - 170) // len(EVENT_TYPES)
        for i, event_type in enumerate(EVENT_TYPES):
            x0 = 170 + i * slot_w
            value = scores.get(event_type, 0.0)
            cv2.putText(out, LABELS[event_type], (x0, h - bar_h // 3), cv2.FONT_HERSHEY_SIMPLEX, font_scale * 0.7, (170, 185, 195), 1, cv2.LINE_AA)
            mx = x0 + int(slot_w * 0.55)
            mw = int(slot_w * 0.38)
            cv2.rectangle(out, (mx, h - bar_h + 6), (mx + mw, h - 6), (60, 70, 80), 1)
            cv2.rectangle(out, (mx, h - bar_h + 6), (mx + int(mw * value), h - 6), COLORS[event_type], -1)
        return out


MERGE_GAP_S = 2.5


def merge_events(events, max_gap_s: float):
    """Join same-type events separated by a short lull (one smoke incident, not three)."""
    merged = []
    for event in sorted(events, key=lambda e: (e.event_type, e.start_frame)):
        last = merged[-1] if merged else None
        if last is not None and last.event_type == event.event_type and event.start_s - last.end_s <= max_gap_s:
            last.end_frame, last.end_s = event.end_frame, event.end_s
            if event.peak_score > last.peak_score:
                last.peak_score, last.peak_frame = event.peak_score, event.peak_frame
                last.bbox, last.snapshot = event.bbox or last.bbox, event.snapshot
            continue
        merged.append(event)
    return sorted(merged, key=lambda e: e.start_frame)


def _event_dict(event: Event, evidence_dir: Path | None, save_evidence: bool, fps: float):
    evidence_path = None
    if save_evidence and evidence_dir is not None and event.snapshot is not None:
        evidence_dir.mkdir(parents=True, exist_ok=True)
        evidence_path = evidence_dir / f"{event.event_type}_{uuid.uuid4().hex[:12]}.jpg"
        cv2.imwrite(str(evidence_path), event.snapshot, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return {
        "event_type": event.event_type,
        "start_frame": event.start_frame,
        "end_frame": event.end_frame,
        "start_s": round(event.start_s, 2),
        "end_s": round(event.end_s, 2),
        "peak_frame": event.peak_frame,
        "confidence": event.confidence,
        "bbox": list(event.bbox) if event.bbox is not None else None,
        "evidence_path": str(evidence_path) if evidence_path else None,
    }


def analyze_video(path, camera_id: str = "cam", kind: str | None = None, save_evidence: bool = False,
                  evidence_dir=None, max_timeline_points: int = 300, enable_person: bool = True) -> dict:
    path = Path(path)
    kind = kind or infer_kind(path.name)
    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise ValueError(f"Unable to open video: {path}")
    fps = capture.get(cv2.CAP_PROP_FPS) or 15.0
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))

    pipeline = FramePipeline(kind=kind, fps=fps, enable_person=enable_person)
    events, timeline = [], []
    frame_index = 0
    started_at = time.perf_counter()
    while True:
        ok, frame = capture.read()
        if not ok:
            break
        result = pipeline.process(frame, frame_index)
        events.extend(result["ended"])
        timeline.append({"frame": frame_index, "t": result["t"], "scores": result["scores"]})
        frame_index += 1
    capture.release()
    events.extend(pipeline.finish())
    processing_ms = (time.perf_counter() - started_at) * 1000

    if len(timeline) > max_timeline_points:
        step = len(timeline) / max_timeline_points
        timeline = [timeline[int(i * step)] for i in range(max_timeline_points)]

    events = merge_events(events, max_gap_s=MERGE_GAP_S)
    out_dir = Path(evidence_dir) if evidence_dir else None
    return {
        "video_filename": path.name,
        "camera_id": camera_id,
        "kind": kind,
        "processing_status": "completed",
        "frames_processed": frame_index,
        "fps": round(float(fps), 2),
        "duration_s": round(frame_index / fps, 2) if fps else 0.0,
        "width": width,
        "height": height,
        "processing_ms": round(processing_ms, 1),
        "analysis_fps": round(frame_index / (processing_ms / 1000), 1) if processing_ms > 0 else 0.0,
        "events": [_event_dict(e, out_dir, save_evidence, fps) for e in events],
        "timeline": timeline,
        "detectors": pipeline.detector_info(),
    }
