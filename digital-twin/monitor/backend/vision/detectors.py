"""Classical computer-vision detectors for engine-room safety and deck surveillance.

Each detector looks at one prepared frame and returns a score in [0, 1] plus an
optional bounding box (in processed-frame pixels). They are deliberately simple,
explainable heuristics that run on a CPU with no model downloads; trained models
are the planned replacement (see docs/STACK_AND_SCALING.md).
"""

from collections import deque
from dataclasses import dataclass

import cv2
import numpy as np

EVENT_TYPES = ("smoke", "fire", "leak", "overheating", "abnormal_motion", "person")

# Frames needed before background models are trusted.
WARMUP_FRAMES = 15

_KERNEL3 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
_KERNEL7 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))


def clip01(value: float) -> float:
    return float(max(0.0, min(1.0, value)))


def ramp(value: float, low: float, high: float) -> float:
    """0 at or below `low`, 1 at or above `high`, linear in between."""
    if high <= low:
        return 1.0 if value >= high else 0.0
    return clip01((value - low) / (high - low))


def largest_box(mask: np.ndarray, min_area: int = 30, union: bool = True):
    """Bounding box (x, y, w, h) of the larger blobs in a binary mask (their union, or the single largest)."""
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    contours = [c for c in contours if cv2.contourArea(c) >= min_area]
    if not contours:
        return None
    if not union:
        x, y, w, h = cv2.boundingRect(max(contours, key=cv2.contourArea))
        return (int(x), int(y), int(w), int(h))
    boxes = [cv2.boundingRect(c) for c in contours]
    x0 = min(b[0] for b in boxes)
    y0 = min(b[1] for b in boxes)
    x1 = max(b[0] + b[2] for b in boxes)
    y1 = max(b[1] + b[3] for b in boxes)
    return (int(x0), int(y0), int(x1 - x0), int(y1 - y0))


def drop_rectangles(mask: np.ndarray, fill_threshold: float = 0.95, min_area: int = 400) -> np.ndarray:
    """Remove blobs that fill their bounding box almost completely.

    Smoke and puddles are irregular; a near-perfect rectangle is a screen, a sign, a
    door, or an on-screen overlay burned into the video.
    """
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for contour in contours:
        area = cv2.contourArea(contour)
        x, y, w, h = cv2.boundingRect(contour)
        if area >= min_area and area / max(w * h, 1) >= fill_threshold:
            cv2.drawContours(mask, [contour], -1, 0, thickness=cv2.FILLED)
    return mask


@dataclass
class FrameContext:
    """Everything detectors share for one frame, computed once."""

    bgr: np.ndarray
    hsv: np.ndarray
    background_hsv: np.ndarray  # HSV of the MOG2 background model (what the scene "normally" looks like)
    gray: np.ndarray
    gradient: np.ndarray  # Sobel magnitude of gray
    motion_mask: np.ndarray  # uint8 0/255
    motion_ratio: float
    global_change: bool  # lighting change or camera shake: most of the frame "moved"
    warming_up: bool


class MotionDetector:
    """MOG2 background subtraction; scores motion that no other detector explains."""

    name = "Motion (MOG2 background subtraction)"
    event_type = "abnormal_motion"

    def __init__(self):
        self.subtractor = cv2.createBackgroundSubtractorMOG2(
            history=150, varThreshold=24, detectShadows=False
        )

    def mask(self, small_bgr: np.ndarray):
        raw = self.subtractor.apply(small_bgr)
        cleaned = cv2.morphologyEx(raw, cv2.MORPH_OPEN, _KERNEL3)
        cleaned = cv2.dilate(cleaned, _KERNEL3, iterations=2)
        ratio = cv2.countNonZero(cleaned) / cleaned.size
        return cleaned, ratio

    def score(self, ctx: FrameContext, explained: np.ndarray):
        if ctx.warming_up or ctx.global_change:
            return 0.0, None
        residual = cv2.bitwise_and(ctx.motion_mask, cv2.bitwise_not(explained))
        ratio = cv2.countNonZero(residual) / residual.size
        return ramp(ratio, 0.004, 0.04), largest_box(residual, min_area=80)


class SmokeDetector:
    """Moving regions that turn the scene brighter and greyer than its learned background.

    Light smoke (and early engine-room smoke/vapour) is semi-transparent and white-grey:
    where it drifts, pixels become brighter and lose colour compared with what the
    background model says that spot normally looks like. Moving dark objects (people,
    shadows) fail the "brighter" test; coloured objects fail the "greyer" test.
    Dark (black) smoke from established fires is a known gap.
    """

    name = "Smoke (moving region brighter and greyer than background)"
    event_type = "smoke"

    def __init__(self):
        self.ema = 0.0
        self.last_mask = None
        self.heat = None  # where smoke has been over the last ~second

    def score(self, ctx: FrameContext):
        h, w = ctx.gray.shape
        self.last_mask = np.zeros((h, w), np.uint8)
        if self.heat is None:
            self.heat = np.zeros((h, w), np.float32)
        if ctx.warming_up or ctx.global_change:
            self.ema *= 0.8
            self.heat *= 0.8
            return self.ema, None
        sat = ctx.hsv[..., 1].astype(np.int16)
        val = ctx.hsv[..., 2].astype(np.int16)
        bg_sat = ctx.background_hsv[..., 1].astype(np.int16)
        bg_val = ctx.background_hsv[..., 2].astype(np.int16)
        cand = (
            (ctx.motion_mask > 0)
            & (sat < 70)
            & ((val - bg_val) > 6)  # brighter than usual
            & ((sat - bg_sat) < 8)  # not more colourful than usual
        )
        mask = cand.astype(np.uint8) * 255
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, _KERNEL7)
        mask = drop_rectangles(mask)
        area = cv2.countNonZero(mask) / mask.size
        raw = ramp(area, 0.001, 0.008)
        self.ema = 0.6 * self.ema + 0.4 * raw
        self.last_mask = mask
        # Box the core of where smoke has accumulated over the last few seconds, so a
        # one-frame flicker (compression noise on a floor line, a reflection) can't win.
        self.heat = 0.97 * self.heat + (mask > 0).astype(np.float32)
        peak = float(self.heat.max())
        box = None
        if peak > 0:
            core = (self.heat >= 0.5 * peak).astype(np.uint8) * 255
            core = cv2.dilate(core, _KERNEL7, iterations=2)
            box = largest_box(core, min_area=30, union=False)
        return clip01(self.ema), box or largest_box(mask, min_area=60, union=False)


class FireDetector:
    """Bright saturated red/orange/yellow pixels that flicker and overlap motion."""

    name = "Fire (flickering flame-colored pixels)"
    event_type = "fire"

    def __init__(self):
        self.history = deque(maxlen=12)
        self.ema = 0.0
        self.last_mask = None

    def score(self, ctx: FrameContext):
        b = ctx.bgr[..., 0].astype(np.int16)
        g = ctx.bgr[..., 1].astype(np.int16)
        r = ctx.bgr[..., 2].astype(np.int16)
        sat = ctx.hsv[..., 1]
        val = ctx.hsv[..., 2]
        cand = (r > 170) & (r >= g) & (g > b) & ((r - b) > 70) & (sat > 90) & (val > 150)
        mask = cand.astype(np.uint8) * 255
        area = cv2.countNonZero(mask) / mask.size
        self.history.append(area)
        self.last_mask = mask
        if ctx.warming_up or ctx.global_change or area == 0:
            self.ema *= 0.8
            return self.ema, None
        mean = float(np.mean(self.history))
        flicker = float(np.std(self.history)) / (mean + 1e-6)
        overlap = cv2.countNonZero(cv2.bitwise_and(mask, ctx.motion_mask)) / max(
            cv2.countNonZero(mask), 1
        )
        raw = (
            ramp(area, 0.0008, 0.008)
            * ramp(overlap, 0.1, 0.4)
            * (0.4 + 0.6 * ramp(flicker, 0.03, 0.15))
        )
        self.ema = 0.6 * self.ema + 0.4 * raw
        return clip01(self.ema), largest_box(mask, min_area=20)


class LeakDetector:
    """Stationary dark region that appears and spreads on the floor (bottom 40%)."""

    name = "Leak (stationary dark region spreading on the floor)"
    event_type = "leak"

    FLOOR_FRACTION = 0.4

    def __init__(self):
        self.background = None
        self.persist = None
        self.ema = 0.0

    def score(self, ctx: FrameContext):
        gray = ctx.gray.astype(np.float32)
        h, w = gray.shape
        if self.background is None:
            self.background = gray.copy()
            self.persist = np.zeros((h, w), np.uint16)
            return 0.0, None
        if ctx.global_change:
            # A lighting change darkens everything; relearn instead of alarming.
            cv2.accumulateWeighted(gray, self.background, 0.3)
            self.persist[:] = 0
            self.ema *= 0.8
            return self.ema, None
        darker = (self.background - gray) > 22
        floor = np.zeros((h, w), bool)
        floor[int(h * (1 - self.FLOOR_FRACTION)):, :] = True
        stationary = ctx.motion_mask == 0
        # Water, oil and fuel puddles are dark and colourless; saturated colour (signs,
        # painted marks, on-screen overlays) is not a leak.
        colourless = ctx.hsv[..., 1] < 80
        dark = darker & floor & stationary & colourless
        self.persist[dark] = np.minimum(self.persist[dark] + 1, 1000)
        self.persist[~dark] = 0
        cv2.accumulateWeighted(gray, self.background, 0.002)
        if ctx.warming_up:
            return 0.0, None
        mask = (self.persist >= 8).astype(np.uint8) * 255
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, _KERNEL3)
        area = cv2.countNonZero(mask) / max(int(floor.sum()), 1)
        raw = ramp(area, 0.003, 0.025)
        self.ema = 0.7 * self.ema + 0.3 * raw
        return clip01(self.ema), largest_box(mask, min_area=40)


class ThermalHotspotDetector:
    """A spot that becomes much hotter than its own baseline. Thermal camera feeds only.

    Brightness stands in for temperature (white = hot). The baseline is learned slowly,
    so a part that heats up over tens of seconds still stands out against it.
    """

    name = "Overheating (thermal hot spot above baseline)"
    event_type = "overheating"

    def __init__(self, enabled: bool):
        self.enabled = enabled
        self.baseline = None
        self.ema = 0.0

    def score(self, ctx: FrameContext):
        if not self.enabled:
            return 0.0, None
        gray = ctx.gray.astype(np.float32)
        if self.baseline is None:
            self.baseline = gray.copy()
        if ctx.warming_up:
            cv2.accumulateWeighted(gray, self.baseline, 0.2)
            return 0.0, None
        hot = (((gray - self.baseline) > 35) & (gray > 130)) | (gray > 235)
        cv2.accumulateWeighted(gray, self.baseline, 0.001)
        mask = cv2.morphologyEx(hot.astype(np.uint8) * 255, cv2.MORPH_OPEN, _KERNEL3)
        area = cv2.countNonZero(mask) / mask.size
        raw = ramp(area, 0.0005, 0.004)
        self.ema = 0.6 * self.ema + 0.4 * raw
        return clip01(self.ema), largest_box(mask, min_area=10, union=False)


class PersonDetector:
    """OpenCV's built-in HOG + linear SVM pedestrian detector (no model download)."""

    name = "Person (HOG pedestrian detector)"
    event_type = "person"
    EVERY_N_FRAMES = 3

    def __init__(self, enabled: bool):
        self.hog = None
        if enabled:
            try:
                self.hog = cv2.HOGDescriptor()
                self.hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())
            except (AttributeError, cv2.error):
                self.hog = None
        self.frame_counter = 0
        self.last = (0.0, None)
        self.ema = 0.0

    @property
    def available(self) -> bool:
        return self.hog is not None

    def score(self, ctx: FrameContext):
        if self.hog is None or ctx.warming_up:
            return 0.0, None
        self.frame_counter += 1
        if self.frame_counter % self.EVERY_N_FRAMES == 0:
            rects, weights = self.hog.detectMultiScale(
                ctx.bgr, winStride=(8, 8), padding=(8, 8), scale=1.05
            )
            best = (0.0, None)
            for rect, weight in zip(rects, np.ravel(weights) if len(rects) else []):
                if float(weight) > best[0]:
                    best = (float(weight), tuple(int(v) for v in rect))
            raw = ramp(best[0], 0.4, 1.4)
            self.ema = 0.5 * self.ema + 0.5 * raw
            self.last = (self.ema, best[1] if raw > 0 else self.last[1])
        return clip01(self.last[0]), self.last[1]
