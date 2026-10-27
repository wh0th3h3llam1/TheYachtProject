"""Perception service: frames in, signed detection statements out.

For every camera there is a reader thread and a worker thread with a one-frame slot between
them. The reader takes frames as fast as the camera sends them; the worker always picks up
the newest one. If the detector is slow, older frames are dropped instead of queued, so the
delay between the scene and the alarm cannot grow.

Every detection is signed with the key of the camera it came from before it leaves this
process. A supervisor restarts a reader or worker that dies and reports the camera as
degraded while it recovers.
"""
from __future__ import annotations

import copy
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

from ..schemas import (T_CAMERA_HEALTH, T_DETECTIONS, T_EVENT_CLOSED, T_EVENT_CONFIRMED, T_HEARTBEAT, ConfirmedEvent,
                       DetectionStatement, FrameDetections, topic)
from ..footage import FootageCatalogue, describe_source
from ..util import new_id, r3, r4
from .analyzer import AnalyzerConfig, FrameAnalyzer
from .health import CameraHealth, HealthConfig
from .models import ModelSet
from .sources import FaultInjector, make_source

log = logging.getLogger("eris_monitor.perception")
T_CONTROL = "control/perception/{camera}"

# Thermal pictures are analysed in grey (white is hot) but shown the way thermal cameras show them: a fixed
# span of grey levels mapped onto a black-purple-orange-yellow palette. Only the picture people see is coloured.
_THERMAL_LUT = cv2.applyColorMap(np.clip((np.arange(256, dtype=np.float32) - 25.0) * 255.0 / 230.0, 0, 255)
                                 .astype(np.uint8).reshape(256, 1), cv2.COLORMAP_INFERNO).reshape(256, 3)


def thermal_palette(frame: np.ndarray) -> np.ndarray:
    """Colour a grey thermal frame (BGR or single channel) for display."""
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
    return _THERMAL_LUT[gray]


class LatestSlot:
    """Holds at most one item. A newer item replaces one that was not taken yet."""

    def __init__(self) -> None:
        self._item: Any = None
        self._cond = threading.Condition()
        self.dropped = 0
        self.taken = 0

    def put(self, item: Any) -> None:
        with self._cond:
            if self._item is not None:
                self.dropped += 1
            self._item = item
            self._cond.notify()

    def get(self, timeout: float) -> Any:
        with self._cond:
            if self._item is None:
                self._cond.wait(timeout)
            item, self._item = self._item, None
            if item is not None:
                self.taken += 1
            return item


@dataclass
class CameraRuntime:
    id: str
    name: str
    space: str
    kind: str
    sensor_type: str
    source: FaultInjector | None
    analyzer: FrameAnalyzer
    health: CameraHealth
    signer: Any
    slot: LatestSlot = field(default_factory=LatestSlot)
    frame_index: int = 0
    frames_in: int = 0
    frames_out: int = 0
    read_failures: int = 0
    restarts: int = 0
    degraded_until: float = 0.0
    last_buffered: float = 0.0
    ms_ema: float = 0.0
    person_present: bool = False
    hot_work: bool = False
    detections: list[dict[str, Any]] = field(default_factory=list)
    threads: dict[str, threading.Thread] = field(default_factory=dict)
    crash_next: bool = False
    finished: bool = False
    source_gen: int = 0                 # goes up each time another source is put on this camera
    _fps_mark: tuple[float, int, int] = (0.0, 0, 0)
    fps_in: float = 0.0
    fps_out: float = 0.0


class PerceptionService:
    name = "perception"

    def __init__(self, bus, clock, keys, vessel, settings, buffer, models: ModelSet | None = None,
                 analyzer_config: AnalyzerConfig | None = None, health_config: HealthConfig | None = None) -> None:
        self.bus, self.clock, self.keys, self.vessel, self.settings, self.buffer = bus, clock, keys, vessel, settings, buffer
        # without a trained model the rules are all there is, so they are kept for real footage too
        self.real_fire_from_model_only = bool(models is not None and getattr(models, "yolo", None) is not None)
        self.models = models or ModelSet()
        self.analyzer_config = analyzer_config or AnalyzerConfig(process_width=settings.process_width)
        self.health_config = health_config or HealthConfig()
        self.process_fps = float(settings.process_fps)
        self.buffer_period = 1.0 / max(1.0, float(getattr(settings, "buffer_fps", 10.0)))
        self.buffer_width = int(getattr(settings, "buffer_width", 960))
        self.jpeg_quality = int(getattr(settings, "jpeg_quality", 80))
        self.cameras: dict[str, CameraRuntime] = {}
        self.catalogue = FootageCatalogue(settings.root)
        self._stop = threading.Event()
        self._supervisor: threading.Thread | None = None
        self._lock = threading.Lock()
        self.started_ts: float | None = None
        for cam in vessel.cameras:
            self.add_camera(cam)

    # ---- set-up ------------------------------------------------------------------
    def _make_analyzer(self, kind: str, attended: bool) -> FrameAnalyzer:
        cfg = copy.copy(self.analyzer_config)
        cfg.attended = attended
        return FrameAnalyzer(kind, yolo=self.models.yolo, person=self.models.person, verifier=self.models.verifier, config=cfg)

    def add_camera(self, spec: dict[str, Any], with_source: bool = True) -> CameraRuntime:
        kind = spec.get("kind") or ("thermal" if spec.get("sensor_type") == "thermal_camera" else "rgb")
        space = next((s for s in self.vessel.spaces if s["id"] == spec["space"]), {})
        attended = bool(spec.get("attended", space.get("attended", True)))
        source = make_source(spec.get("source"), kind=kind, root=self.settings.root) if with_source else None
        cam = CameraRuntime(id=spec["id"], name=spec.get("name", spec["id"]), space=spec["space"], kind=kind,
                            sensor_type=spec.get("sensor_type", "camera"), source=source,
                            analyzer=self._make_analyzer(kind, attended), health=CameraHealth(spec["id"], self.health_config),
                            signer=self.keys.get(spec["id"]))
        cam.source_spec = dict(spec.get("source") or {})
        cam.default_spec = dict(cam.source_spec)       # what vessel.yaml says this camera shows; "reset" returns to it
        cam.short_name = spec.get("short_name") or cam.name
        self.cameras[cam.id] = cam
        return cam

    def start(self) -> None:
        self.started_ts = self.clock.now()
        self.bus.subscribe("control/perception/+", self._on_control, "perception.control")
        self._stop.clear()
        for cam in self.cameras.values():
            if cam.source is not None:
                self._spawn(cam, "reader")
                self._spawn(cam, "worker")
        self._supervisor = threading.Thread(target=self._supervise, name="perception-supervisor", daemon=True)
        self._supervisor.start()

    def stop(self) -> None:
        self._stop.set()
        for cam in self.cameras.values():
            for th in cam.threads.values():
                th.join(timeout=2.0)
            if cam.source is not None:
                try:
                    cam.source.close()
                except Exception:
                    pass
        if self._supervisor is not None:
            self._supervisor.join(timeout=2.0)


    # ---- threads -------------------------------------------------------------------



    # ---- one frame -------------------------------------------------------------------
    def _buffer(self, cam: CameraRuntime, frame: np.ndarray, ts: float) -> None:
        if ts - cam.last_buffered < self.buffer_period - 1e-3:
            return
        h, w = frame.shape[:2]
        if w > self.buffer_width:
            frame = cv2.resize(frame, (self.buffer_width, int(round(h * self.buffer_width / w))), interpolation=cv2.INTER_AREA)
        if cam.kind == "thermal" and frame.ndim == 3:
            frame = thermal_palette(frame)
        ok, jpg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, self.jpeg_quality])
        if ok:
            self.buffer.put(cam.id, ts, jpg.tobytes())
            cam.last_buffered = ts

    def process_frame(self, camera_id: str, frame: np.ndarray, ts: float, captured_ts: float | None = None,
                      buffer: bool = True, publish: bool = True, meta: dict[str, Any] | None = None,
                      analyzer=None) -> dict[str, Any]:
        """Analyse one frame, sign what was found and publish it. Also usable without threads.

        ``meta`` is what the source reported about the frame (``FrameSource.meta``).
        """
        cam = self.cameras[camera_id]
        if buffer:
            self._buffer(cam, frame, ts)
        analysis = (analyzer or cam.analyzer).analyze(frame, ts, sim_persons=(meta or {}).get("sim_persons"))
        cam.frame_index += 1
        statements = []
        # On real footage the colour/motion rules raised fire or smoke on 33 of 47 negative clips, the trained model on
        # 4 (ml/evaluation/video_benchmark.json), and the leak rule fired on shadows and wet-looking deck plates. Real feeds
        # therefore drop rule hazard statements (leaks then come from the bilge sensor); the rules stay on for the
        # synthetic scenes they were written for.
        model_only = getattr(cam, "source_spec", {}).get("type") == "file" and self.real_fire_from_model_only
        for c in analysis.candidates:
            if model_only and c["cls"] in ("fire", "smoke", "leak") and c["detector"].startswith("rules"):
                continue
            st = DetectionStatement(
                id=new_id("stm"), source=f"perception:{cam.id}", ts=r3(ts), sensor_id=cam.id, space=cam.space,
                detector=c["detector"], detector_version=c["detector_version"] or "", cls=c["cls"],
                confidence=r4(min(1.0, max(0.0, c["confidence"]))),
                bbox=[r4(min(1.0, max(0.0, v))) for v in c["bbox"]] if c.get("bbox") else None,
                frame_index=cam.frame_index, note=c.get("note")).model_dump()
            statements.append(cam.signer.sign(st))
        msg = FrameDetections(id=new_id("frm"), source=f"perception:{cam.id}", ts=r3(ts), camera=cam.id, space=cam.space,
                              frame_index=cam.frame_index, statements=statements, captured_ts=r3(captured_ts or ts),
                              inference_ms=analysis.inference_ms, person_present=analysis.person_present).model_dump()
        cam.frames_out += 1
        cam.ms_ema = analysis.inference_ms if cam.ms_ema == 0 else 0.9 * cam.ms_ema + 0.1 * analysis.inference_ms
        cam.person_present = analysis.person_present
        cam.detections = [{"cls": s["cls"], "confidence": s["confidence"], "bbox": s["bbox"], "detector": s["detector"]}
                          for s in statements]
        for change in cam.health.on_frame(frame, ts):
            self._health_change(cam, change)
        if publish:
            self.bus.publish(topic(T_DETECTIONS, camera=cam.id), msg)
        return msg

    # ---- camera health -----------------------------------------------------------------


    # ---- what the picture is ---------------------------------------------------------------
    def is_default(self, cam: CameraRuntime) -> bool:
        """Is the camera showing the source vessel.yaml gives it (and not a clip or scene someone started)?"""
        return getattr(cam, "source_spec", {}) == getattr(cam, "default_spec", {})


    def tick(self, now: float | None = None) -> None:
        """About once a second: notice lost cameras and publish each camera's status."""
        now = self.clock.now() if now is None else now
        degraded = False
        for cam in self.cameras.values():
            if not cam.finished:
                for change in cam.health.on_tick(now):
                    self._health_change(cam, change)
            t_mark, n_in, n_out = cam._fps_mark
            if now - t_mark >= 0.5:
                if t_mark:
                    cam.fps_in = (cam.frames_in - n_in) / (now - t_mark)
                    cam.fps_out = (cam.frames_out - n_out) / (now - t_mark)
                cam._fps_mark = (now, cam.frames_in, cam.frames_out)
            status = self.camera_status(cam, now)
            degraded |= status["state"] not in ("ok", "starting")
            self.bus.publish(topic(T_CAMERA_HEALTH, camera=cam.id), status)
        self.bus.publish(topic(T_HEARTBEAT, service=self.name), {
            "id": new_id("hb"), "type": "heartbeat", "source": self.name, "ts": r3(now), "schema_version": "1.0",
            "service": self.name, "status": "degraded" if degraded else "ok", "pid": os.getpid(),
            "detail": {"cameras": len(self.cameras), "restarts": sum(c.restarts for c in self.cameras.values()),
                       "models": {"detector": getattr(self.models.yolo, "version", None),
                                  "person": getattr(self.models.person, "version", None),
                                  "verifier": getattr(self.models.verifier, "version", None)}}})

    def status(self) -> dict[str, Any]:
        now = self.clock.now()
        return {"cameras": [self.camera_status(c, now) for c in self.cameras.values()], "models": self.models.info(),
                "process_fps": self.process_fps}

    # ---- demo and failure-injection controls ---------------------------------------------

