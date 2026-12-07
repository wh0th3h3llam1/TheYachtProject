"""Event processor: turns per-frame detections into confirmed events.

A single frame with a high score is not an alarm. A hazard becomes an event only after its
confidence has stayed at or above the on-threshold for a minimum time, and the event closes
only after it has stayed below a lower off-threshold for a minimum time (hysteresis). That
is what keeps flicker, reflections and one-frame glitches from reaching the crew.

The processor is driven entirely by message timestamps, never by the wall clock, so a
recorded clip gives the same events at any replay speed.
"""
from __future__ import annotations

import threading

import logging
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from ..schemas import (T_EVENT_CLOSED, T_EVENT_CONFIRMED, T_EVENT_SUSTAINED, VISION_HAZARDS, ConfirmedEvent)
from ..util import new_id, r3, r4

log = logging.getLogger("eris_monitor.events")


@dataclass
class TrackParams:
    on_thr: float = 0.45
    off_thr: float = 0.20
    on_s: float = 0.6
    off_s: float = 1.6
    min_frames: int = 3


@dataclass
class Track:
    state: str = "idle"  # idle | active
    run_start: float | None = None
    run_first_captured: float | None = None
    run_frames: int = 0
    run_statements: list[dict] = field(default_factory=list)
    below_since: float | None = None
    event_id: str | None = None
    start_ts: float = 0.0
    peak: float = 0.0
    peak_statement_id: str | None = None
    last_sustain: float = 0.0
    last_ts: float = 0.0
    last_alert_ts: float | None = None
    last_alert_event: str | None = None
    hits: deque = field(default_factory=lambda: deque(maxlen=5))
    suppressed_frames: int = 0


def detector_family(name: str) -> str:
    return "rules" if name.startswith("rules") else "yolo"


def _area(b: list[float] | None) -> float:
    return 0.0 if not b else max(0.0, b[2]) * max(0.0, b[3])


def _near(flame: list[float] | None, person: list[float] | None, reach: float) -> bool:
    if not flame or not person:
        return False
    cx, cy = flame[0] + flame[2] / 2, flame[1] + flame[3] / 2
    px0, py0 = person[0] - person[2] * reach, person[1] - person[3] * reach
    px1, py1 = person[0] + person[2] * (1 + reach), person[1] + person[3] * (1 + reach)
    return px0 <= cx <= px1 and py0 <= cy <= py1


class EventProcessor:
    name = "events"

    def __init__(self, bus, policy: dict[str, Any], hazards: tuple[str, ...] = VISION_HAZARDS) -> None:
        self.bus = bus
        self.policy = policy
        self.hazards = hazards
        conf = policy["confirmation"]
        self.mode = conf.get("mode", "hysteresis")
        self.detectors = conf.get("detectors", "both")
        self.kn = conf.get("k_of_n") or {"k": 3, "n": 5, "min_confidence": 0.45}
        self.params = {h: TrackParams(**{**conf.get("defaults", {}), **(conf.get("hazards", {}).get(h) or {})})
                       for h in hazards}
        self.cooldown_s = float(policy.get("cooldown_s", 60))
        self.sustain_every = float(policy.get("sustain_every_s", 1.0))
        self.silence_s = float(policy.get("close_after_silence_s", 30))
        self.hot_work = policy.get("hot_work") or {"enabled": False}
        # Hot-work permits per space: {space: {"until": ts, "by": operator}}. Without a valid permit a small flame next
        # to a person is NOT set aside: a fire starting next to a crew member looks exactly like that.
        self.permits: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()   # on_frame runs on the bus thread, tick on the housekeeping thread
        self.tracks: dict[tuple[str, str], Track] = {}
        self.confirmed = 0
        self.closed = 0
        self.suppressed_hot_work = 0
        self.frames = 0

    def start(self) -> None:
        self.bus.subscribe("perception/+/detections", self.on_frame, "events.frames")

    def declare_hot_work(self, space: str, until: float, by: str) -> dict[str, Any]:
        """Record a hot-work permit for a space (welding, cutting) until a time. Returns the permit."""
        with self._lock:
            self.permits[space] = {"space": space, "until": float(until), "by": by}
            return dict(self.permits[space])

    def end_hot_work(self, space: str) -> None:
        with self._lock:
            self.permits.pop(space, None)

    def permit_active(self, space: str, ts: float) -> bool:
        p = self.permits.get(space)
        return bool(p and ts <= p["until"])

    def on_frame(self, topic: str, msg: dict[str, Any]) -> None:
        with self._lock:
            self._on_frame(msg)

    # ------------------------------------------------------------------------------
    def _on_frame(self, msg: dict[str, Any]) -> None:
        camera, space, ts = msg["camera"], msg["space"], float(msg["ts"])
        self.frames += 1
        best: dict[str, dict] = {}
        persons: list[dict] = []
        for st in msg.get("statements") or []:
            cls = st.get("cls")
            if cls == "person":
                if float(st.get("confidence") or 0) >= float(self.hot_work.get("person_min_confidence", 0.4)):
                    persons.append(st)
                continue
            if cls not in self.hazards:
                continue
            if self.detectors != "both" and detector_family(st.get("detector", "")) != self.detectors:
                continue
            if cls not in best or st["confidence"] > best[cls]["confidence"]:
                best[cls] = st
        need_permit = bool(self.hot_work.get("require_permit", True))
        if self.hot_work.get("enabled") and persons and "fire" in best and (not need_permit or self.permit_active(space, ts)):
            flame = best["fire"]
            reach = float(self.hot_work.get("reach", 0.6))
            area = _area(flame.get("bbox"))
            beside = [p for p in persons if _near(flame.get("bbox"), p.get("bbox"), reach)]
            near = bool(beside)
            # torch size: small in the frame, or small next to the person holding it (never above the ceiling)
            ratio = self.hot_work.get("max_flame_to_person")
            small = area <= float(self.hot_work.get("max_flame_area", 0.03)) or (
                ratio is not None and area <= float(self.hot_work.get("max_flame_area_ceiling", 0.03))
                and any(area <= float(ratio) * _area(p.get("bbox")) for p in beside))
            track = self.tracks.get((camera, "fire"))
            if small and near and not (track and track.state == "active"):
                best.pop("fire")
                self.suppressed_hot_work += 1
                t = self.tracks.setdefault((camera, "fire"), Track())
                t.suppressed_frames += 1
        for hazard in self.hazards:
            key = (camera, hazard)
            st = best.get(hazard)
            if st is None and key not in self.tracks:
                continue
            self._step(self.tracks.setdefault(key, Track()), camera, space, hazard, ts, st, msg)

    def _step(self, t: Track, camera: str, space: str, hazard: str, ts: float, st: dict | None, msg: dict) -> None:
        p = self.params[hazard]
        conf = float(st["confidence"]) if st else 0.0
        t.last_ts = ts
        if t.state == "idle":
            if self.mode == "k_of_n":
                if t.hits.maxlen != int(self.kn["n"]):
                    t.hits = deque(t.hits, maxlen=int(self.kn["n"]))
                hit = conf >= float(self.kn["min_confidence"])
                t.hits.append((ts, st if hit else None, msg.get("captured_ts")))
                good = [h for h in t.hits if h[1] is not None]
                if len(good) >= int(self.kn["k"]):
                    t.run_start, t.run_first_captured = good[0][0], good[0][2]
                    t.run_statements = [h[1] for h in good]
                    self._confirm(t, camera, space, hazard, ts)
                return
            if conf >= p.on_thr:
                if t.run_start is None:
                    t.run_start, t.run_frames, t.run_statements = ts, 0, []
                    t.run_first_captured = msg.get("captured_ts")
                t.run_frames += 1
                t.run_statements.append(st)
                if len(t.run_statements) > 12:
                    t.run_statements.pop(1)  # keep the first and the most recent
                if ts - t.run_start >= p.on_s - 1e-6 and t.run_frames >= p.min_frames:
                    self._confirm(t, camera, space, hazard, ts)
            else:
                t.run_start, t.run_frames, t.run_statements = None, 0, []
            return
        # active
        if st is not None and conf > t.peak:
            t.peak, t.peak_statement_id = conf, st["id"]
        if conf >= p.off_thr:
            t.below_since = None
            if st is not None and ts - t.last_sustain >= self.sustain_every - 1e-6:
                t.last_sustain = ts
                self.bus.publish(T_EVENT_SUSTAINED, {"event_id": t.event_id, "ts": r3(ts), "camera": camera, "space": space,
                                                     "hazard": hazard, "peak_confidence": r4(t.peak),
                                                     "peak_statement_id": t.peak_statement_id, "statement": st})
        else:
            if t.below_since is None:
                t.below_since = ts
            if ts - t.below_since >= p.off_s - 1e-6:
                self._close(t, camera, space, hazard, t.below_since)

    def _confirm(self, t: Track, camera: str, space: str, hazard: str, ts: float) -> None:
        stmts = [s for s in t.run_statements if s]
        peak = max(stmts, key=lambda s: s["confidence"])
        t.state, t.event_id, t.start_ts = "active", new_id("evt"), float(t.run_start or ts)
        t.peak, t.peak_statement_id, t.last_sustain, t.below_since = float(peak["confidence"]), peak["id"], ts, None
        within = None
        if t.last_alert_ts is not None and ts - t.last_alert_ts < self.cooldown_s:
            within = t.last_alert_event
        else:
            t.last_alert_ts, t.last_alert_event = ts, t.event_id
        event = ConfirmedEvent(
            id=t.event_id, source="events", ts=r3(ts), hazard=hazard, space=space, camera=camera, sensor_id=camera,
            origin="vision", start_ts=r3(t.start_ts), peak_confidence=r4(t.peak), peak_statement_id=t.peak_statement_id,
            statement_ids=[s["id"] for s in stmts], statements=stmts, mode=self.mode,
            detectors=sorted({s.get("detector", "") for s in stmts}), within_cooldown_of=within,
            first_frame_ts=t.run_first_captured)
        self.confirmed += 1
        t.run_start, t.run_frames, t.run_statements = None, 0, []
        t.hits.clear()
        self.bus.publish(T_EVENT_CONFIRMED, event.model_dump())

    def _close(self, t: Track, camera: str, space: str, hazard: str, end_ts: float, note: str | None = None) -> None:
        self.closed += 1
        msg = {"event_id": t.event_id, "ts": r3(end_ts), "end_ts": r3(end_ts), "camera": camera, "space": space,
               "hazard": hazard, "peak_confidence": r4(t.peak), "duration_s": r3(end_ts - t.start_ts), "note": note}
        t.state, t.event_id, t.below_since = "idle", None, None
        t.run_start, t.run_frames, t.run_statements = None, 0, []
        self.bus.publish(T_EVENT_CLOSED, msg)

    def tick(self, now: float) -> None:
        """Close events whose camera has gone silent."""
        with self._lock:
            self._tick(now)

    def _tick(self, now: float) -> None:
        for (camera, hazard), t in list(self.tracks.items()):
            if t.state == "active" and now - t.last_ts > self.silence_s:
                self._close(t, camera, "", hazard, t.last_ts, note="camera stopped sending frames")

    def flush(self, now: float) -> None:
        """Close everything that is open (end of a replayed clip)."""
        for (camera, hazard), t in list(self.tracks.items()):
            if t.state == "active":
                self._close(t, camera, "", hazard, now, note="end of stream")

    def reset(self) -> None:
        self.tracks.clear()

    def restart(self, now: float, note: str = "demo reset") -> None:
        """Close every open camera event and forget every track, so that the same hazard shown again straight
        after a demo reset is a new event."""
        with self._lock:
            for (camera, hazard), t in list(self.tracks.items()):
                if t.state == "active":
                    self._close(t, camera, "", hazard, max(now, t.last_ts), note=note)
            self.tracks.clear()

    def open_events(self) -> list[dict[str, Any]]:
        return [{"event_id": t.event_id, "camera": c, "hazard": h, "start_ts": t.start_ts, "peak_confidence": t.peak}
                for (c, h), t in self.tracks.items() if t.state == "active"]
