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

