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


