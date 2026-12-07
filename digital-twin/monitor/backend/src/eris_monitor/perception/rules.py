"""Rule-based detectors (OpenCV, CPU only).

These are deliberately simple, explainable heuristics. They cover the hazards the trained
model does not (liquid on the deck, a thermal hot spot, unusual movement) and act as a
cross-check for the ones it does (smoke, fire). Each returns a score in [0, 1] and a box.

All time constants are in seconds. The detectors are told how long it has been since the
previous frame, so they behave the same at 5 frames a second as at 15.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import cv2
import numpy as np

REF_FPS = 15.0  # the rate the original per-frame constants were chosen at
WARMUP_S = 1.0
WARMUP_MIN_FRAMES = 5
RULE_VERSION = "2.1"
# While smoke or fire is being detected the background model stops learning, so a plume that
# hangs in the air is not absorbed into "what the room normally looks like" after ten seconds
# and the detection lasts as long as the hazard does. The hold is capped: a change that is
# still there after this long (something white left in view) is accepted as the new normal.
HOLD_SCORE = 0.5
HOLD_MAX_S = 300.0

_K3 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
_K7 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))


def clip01(v: float) -> float:
    return float(max(0.0, min(1.0, v)))


def ramp(value: float, low: float, high: float) -> float:
    """0 at or below ``low``, 1 at or above ``high``, linear in between."""
    if high <= low:
        return 1.0 if value >= high else 0.0
    return clip01((value - low) / (high - low))


def steps(dt: float) -> float:
    """How many reference-rate frames ``dt`` seconds is worth."""
    return max(0.25, min(15.0, dt * REF_FPS))


def blend(alpha: float, dt: float) -> float:
    """Per-frame smoothing weight ``alpha`` at the reference rate, converted to this frame gap."""
    return 1.0 - (1.0 - alpha) ** steps(dt)


def largest_box(mask: np.ndarray, min_area: int = 30, union: bool = True):
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    contours = [c for c in contours if cv2.contourArea(c) >= min_area]
    if not contours:
        return None
    if not union:
        return tuple(int(v) for v in cv2.boundingRect(max(contours, key=cv2.contourArea)))
    boxes = [cv2.boundingRect(c) for c in contours]
    x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    x1, y1 = max(b[0] + b[2] for b in boxes), max(b[1] + b[3] for b in boxes)
    return (int(x0), int(y0), int(x1 - x0), int(y1 - y0))


def drop_rectangles(mask: np.ndarray, fill: float = 0.95, min_area: int = 400) -> np.ndarray:
    """Remove blobs that fill their bounding box: screens, signs, doors, burned-in overlays."""
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for c in contours:
        area = cv2.contourArea(c)
        _, _, w, h = cv2.boundingRect(c)
        if area >= min_area and area / max(w * h, 1) >= fill:
            cv2.drawContours(mask, [c], -1, 0, thickness=cv2.FILLED)
    return mask


@dataclass
class FrameContext:
    """Everything the detectors share for one frame, computed once."""

    bgr: np.ndarray
    hsv: np.ndarray
    background_bgr: np.ndarray  # what the scene normally looks like (background model)
    background_hsv: np.ndarray
    gray: np.ndarray
    motion_mask: np.ndarray  # uint8 0/255
    motion_ratio: float
    global_change: bool  # lighting change or camera shake: most of the frame "moved"
    warming_up: bool
    dt: float


class MotionModel:
    """MOG2 background subtraction, with the learning rate tied to elapsed time."""

    def __init__(self) -> None:
        self.sub = cv2.createBackgroundSubtractorMOG2(history=150, varThreshold=24, detectShadows=False)
        self.frames = 0
        self.held_s = 0.0  # how long learning has been frozen by a detected hazard

    def mask(self, bgr: np.ndarray, dt: float, hold: bool = False):
        if self.frames < WARMUP_MIN_FRAMES:
            lr = -1.0
        elif hold and self.held_s < HOLD_MAX_S:
            lr = 0.0
            self.held_s += dt
        else:
            lr = min(0.5, steps(dt) / 150.0)
            if not hold:
                self.held_s = 0.0
        raw = self.sub.apply(bgr, learningRate=lr)
        self.frames += 1
        cleaned = cv2.dilate(cv2.morphologyEx(raw, cv2.MORPH_OPEN, _K3), _K3, iterations=2)
        return cleaned, cv2.countNonZero(cleaned) / cleaned.size

    def background(self, like: np.ndarray) -> np.ndarray:
        bg = self.sub.getBackgroundImage()
        return like if bg is None or bg.shape != like.shape else bg

    @staticmethod
    def residual_size(ctx: FrameContext, explained: np.ndarray):
        """How much is moving that no more specific detector explains, as a 0..1 size score.

        Full score at 1.5 % of the picture: a drum rolling across the deck or a person walking
        through. Whether that is worth reporting also depends on how long it lasts, which
        :class:`Persistence` adds.
        """
        if ctx.warming_up or ctx.global_change:
            return 0.0, None
        residual = cv2.bitwise_and(ctx.motion_mask, cv2.bitwise_not(explained))
        return ramp(cv2.countNonZero(residual) / residual.size, 0.003, 0.015), largest_box(residual, min_area=80)


class Persistence:
    """Turns "something is moving" into a score that needs time to build.

    A flame catching, a door swinging or a light flickering moves a lot for a moment. Abnormal
    motion is movement that keeps going, so the size score is scaled by how long it has lasted
    (nothing before 0.4 s, full after 1.6 s). Short gaps wind the clock back instead of
    resetting it.
    """

    ON, T_LOW, T_HIGH = 0.3, 0.4, 1.6

    def __init__(self) -> None:
        self.lasted_s = 0.0

    def update(self, size: float, dt: float) -> float:
        if size >= self.ON:
            self.lasted_s = min(self.lasted_s + dt, 10.0)
        else:
            self.lasted_s = max(0.0, self.lasted_s - 2.0 * dt)
        return size * ramp(self.lasted_s, self.T_LOW, self.T_HIGH)


class SmokeRule:
    """A moving region that makes the scene brighter and greyer than its learned background.

    Light smoke and vapour are semi-transparent and white-grey. Moving dark objects fail the
    "brighter" test and coloured objects fail the "greyer" test. The glow a flame throws on
    its surroundings also brightens them, but it shifts them towards red, so the brightening
    must be colour-neutral as well. Dense black smoke is a known gap of this rule; the trained
    model covers it.
    """

    name = "rules.smoke"

    def __init__(self) -> None:
        self.ema = 0.0
        self.last_mask: np.ndarray | None = None
        self.heat: np.ndarray | None = None

    def score(self, ctx: FrameContext):
        h, w = ctx.gray.shape
        self.last_mask = np.zeros((h, w), np.uint8)
        if self.heat is None:
            self.heat = np.zeros((h, w), np.float32)
        k = steps(ctx.dt)
        if ctx.warming_up or ctx.global_change:
            self.ema *= 0.8 ** k
            self.heat *= 0.8 ** k
            return self.ema, None
        sat, val = ctx.hsv[..., 1].astype(np.int16), ctx.hsv[..., 2].astype(np.int16)
        bg_sat, bg_val = ctx.background_hsv[..., 1].astype(np.int16), ctx.background_hsv[..., 2].astype(np.int16)
        warm = (ctx.bgr[..., 2].astype(np.int16) - ctx.bgr[..., 0]) - (ctx.background_bgr[..., 2].astype(np.int16) - ctx.background_bgr[..., 0])
        cand = (ctx.motion_mask > 0) & (sat < 70) & ((val - bg_val) > 6) & ((sat - bg_sat) < 8) & (warm < 5)
        mask = drop_rectangles(cv2.morphologyEx(cand.astype(np.uint8) * 255, cv2.MORPH_CLOSE, _K7))
        raw = ramp(cv2.countNonZero(mask) / mask.size, 0.001, 0.008)
        a = blend(0.4, ctx.dt)
        self.ema = (1 - a) * self.ema + a * raw
        self.last_mask = mask
        # Box the core of where smoke has been over the last few seconds, so a one-frame
        # flicker (compression noise, a reflection) cannot place the box.
        self.heat = (0.97 ** k) * self.heat + (mask > 0).astype(np.float32) * k
        peak = float(self.heat.max())
        box = None
        if peak > 0:
            core = cv2.dilate((self.heat >= 0.5 * peak).astype(np.uint8) * 255, _K7, iterations=2)
            box = largest_box(core, min_area=30, union=False)
        return clip01(self.ema), box or largest_box(mask, min_area=60, union=False)


class FireRule:
    """Bright saturated red, orange and yellow pixels that flicker and overlap motion."""

    name = "rules.fire"

    def __init__(self) -> None:
        self.history: deque = deque(maxlen=12)
        self.ema = 0.0
        self.last_mask: np.ndarray | None = None

    def score(self, ctx: FrameContext):
        b, g, r = (ctx.bgr[..., i].astype(np.int16) for i in range(3))
        sat, val = ctx.hsv[..., 1], ctx.hsv[..., 2]
        mask = ((r > 170) & (r >= g) & (g > b) & ((r - b) > 70) & (sat > 90) & (val > 150)).astype(np.uint8) * 255
        area = cv2.countNonZero(mask) / mask.size
        self.history.append(area)
        self.last_mask = mask
        if ctx.warming_up or ctx.global_change or area == 0:
            self.ema *= 0.8 ** steps(ctx.dt)
            return self.ema, None
        mean = float(np.mean(self.history))
        flicker = float(np.std(self.history)) / (mean + 1e-6)
        overlap = cv2.countNonZero(cv2.bitwise_and(mask, ctx.motion_mask)) / max(cv2.countNonZero(mask), 1)
        raw = ramp(area, 0.0008, 0.008) * ramp(overlap, 0.1, 0.4) * (0.4 + 0.6 * ramp(flicker, 0.03, 0.15))
        a = blend(0.4, ctx.dt)
        self.ema = (1 - a) * self.ema + a * raw
        return clip01(self.ema), largest_box(mask, min_area=20)


class LeakRule:
    """A dark, colourless region that appears on the deck (bottom 40 %), stays still and spreads."""

    name = "rules.leak"
    FLOOR_FRACTION = 0.4
    PERSIST_S = 8 / REF_FPS
    HOLD_MAX_S = 600.0  # a dark patch still there after this long is accepted as part of the deck

    def __init__(self) -> None:
        self.background: np.ndarray | None = None
        self.persist: np.ndarray | None = None
        self.ema = 0.0
        self.last_mask: np.ndarray | None = None  # darker-than-normal deck, moving edge included

    def score(self, ctx: FrameContext):
        gray = ctx.gray.astype(np.float32)
        h, w = gray.shape
        self.last_mask = None
        if self.background is None:
            self.background = gray.copy()
            self.persist = np.zeros((h, w), np.float32)
            return 0.0, None
        if ctx.global_change:
            # A lighting change darkens everything: relearn rather than alarm.
            cv2.accumulateWeighted(gray, self.background, blend(0.3, ctx.dt))
            self.persist[:] = 0
            self.ema *= 0.8 ** steps(ctx.dt)
            return self.ema, None
        floor = np.zeros((h, w), bool)
        floor[int(h * (1 - self.FLOOR_FRACTION)):, :] = True
        darker = ((self.background - gray) > 22) & floor & (ctx.hsv[..., 1] < 80)
        self.last_mask = darker.astype(np.uint8) * 255
        dark = darker & (ctx.motion_mask == 0)
        self.persist[dark] += ctx.dt
        self.persist[~dark] = 0
        # The deck's normal look is learned slowly, but not under a patch that is being reported:
        # otherwise a puddle that just sits there would fade out of the detector in half a minute.
        learn = ~((self.persist >= self.PERSIST_S) & (self.persist < self.HOLD_MAX_S))
        cv2.accumulateWeighted(gray, self.background, blend(0.002, ctx.dt), mask=learn.astype(np.uint8))
        if ctx.warming_up:
            return 0.0, None
        mask = cv2.morphologyEx((self.persist >= self.PERSIST_S).astype(np.uint8) * 255, cv2.MORPH_OPEN, _K3)
        raw = ramp(cv2.countNonZero(mask) / max(int(floor.sum()), 1), 0.003, 0.025)
        a = blend(0.3, ctx.dt)
        self.ema = (1 - a) * self.ema + a * raw
        return clip01(self.ema), largest_box(mask, min_area=40)


class HotSpotRule:
    """A spot that becomes much hotter than its own baseline. Thermal cameras only.

    Brightness stands in for temperature (white is hot). The baseline is learned slowly, so
    a part that heats up over tens of seconds still stands out against it.
    """

    name = "rules.hotspot"

    def __init__(self) -> None:
        self.baseline: np.ndarray | None = None
        self.held: np.ndarray | None = None  # seconds each pixel has been hot
        self.ema = 0.0

    def score(self, ctx: FrameContext):
        gray = ctx.gray.astype(np.float32)
        if self.baseline is None:
            self.baseline = gray.copy()
            self.held = np.zeros(gray.shape, np.float32)
        if ctx.warming_up:
            cv2.accumulateWeighted(gray, self.baseline, blend(0.2, ctx.dt))
            return 0.0, None
        hot = (((gray - self.baseline) > 35) & (gray > 130)) | (gray > 235)
        self.held[hot] += ctx.dt
        self.held[~hot] = 0
        # the baseline is not learned under a hot spot (up to the hold limit), so a part that
        # stays hot stays reported
        learn = ~(hot & (self.held < HOLD_MAX_S))
        cv2.accumulateWeighted(gray, self.baseline, blend(0.001, ctx.dt), mask=learn.astype(np.uint8))
        mask = cv2.morphologyEx(hot.astype(np.uint8) * 255, cv2.MORPH_OPEN, _K3)
        raw = ramp(cv2.countNonZero(mask) / mask.size, 0.0005, 0.004)
        a = blend(0.4, ctx.dt)
        self.ema = (1 - a) * self.ema + a * raw
        return clip01(self.ema), largest_box(mask, min_area=10, union=False)


class RuleSet:
    """All rule detectors for one camera. Stateful: one instance per camera."""

    def __init__(self, kind: str = "rgb") -> None:
        self.kind = kind  # rgb | thermal
        self.motion = MotionModel()
        self.smoke, self.fire, self.leak, self.hot = SmokeRule(), FireRule(), LeakRule(), HotSpotRule()
        self.persistence: dict[str, Persistence] = {}
        self.t0: float | None = None
        self.last_t: float | None = None
        self.frames = 0
        self.ratio_slow = 0.0  # moving fraction of the picture, smoothed over about 1.5 s
        self.global_change = False

    def prepare(self, small_bgr: np.ndarray, t: float) -> FrameContext:
        if self.t0 is None:
            self.t0 = t
        dt = 1.0 / REF_FPS if self.last_t is None else max(1e-3, t - self.last_t)
        self.last_t = t
        blurred = cv2.GaussianBlur(small_bgr, (3, 3), 0)
        gray = cv2.cvtColor(blurred, cv2.COLOR_BGR2GRAY)
        hsv = cv2.cvtColor(blurred, cv2.COLOR_BGR2HSV)
        hold = (not self.global_change) and max(self.smoke.ema, self.fire.ema) >= HOLD_SCORE
        motion_mask, ratio = self.motion.mask(blurred, dt, hold=hold)
        warming = (t - self.t0) < WARMUP_S or self.frames < WARMUP_MIN_FRAMES
        self.frames += 1
        # A lighting change or a knocked camera makes most of the picture "move" at once. Smoke
        # filling the room also ends up covering most of it, but it gets there gradually, so
        # only a sudden jump counts as a global change. It ends when the picture has settled.
        if warming:
            self.global_change = False
        elif self.global_change:
            self.global_change = ratio > 0.3
        else:
            self.global_change = ratio > 0.5 and self.ratio_slow < 0.25
        self.ratio_slow += blend(0.045, dt) * (ratio - self.ratio_slow)
        background = self.motion.background(blurred)
        return FrameContext(bgr=blurred, hsv=hsv, background_bgr=background, background_hsv=cv2.cvtColor(background, cv2.COLOR_BGR2HSV),
                            gray=gray, motion_mask=motion_mask, motion_ratio=ratio,
                            global_change=self.global_change, warming_up=warming, dt=dt)

    def scores(self, ctx: FrameContext) -> dict[str, tuple[float, tuple | None]]:
        """Scores for smoke, fire, leak and overheating (motion is scored later, see ``motion_residual``)."""
        if self.kind == "thermal":
            self.smoke.last_mask = self.fire.last_mask = None
            return {"overheating": self.hot.score(ctx)}
        return {"smoke": self.smoke.score(ctx), "fire": self.fire.score(ctx), "leak": self.leak.score(ctx)}

    def motion_residual(self, ctx: FrameContext, exclude_px: tuple | list = (), key: str = "all") -> tuple[float, tuple | None]:
        """Sustained movement that neither the smoke rule, the fire rule nor the given boxes explain.

        ``exclude_px`` holds pixel boxes (x, y, w, h) of things that are allowed to move, such
        as a person who is expected to be in the space. ``key`` names the variant, because each
        variant keeps its own clock for how long the movement has lasted. Call it once per
        frame and variant.
        """
        zeros = np.zeros_like(ctx.motion_mask)
        fire_mask = cv2.dilate(self.fire.last_mask, np.ones((9, 9), np.uint8)) if self.fire.last_mask is not None else zeros
        explained = cv2.bitwise_or(self.smoke.last_mask if self.smoke.last_mask is not None else zeros, fire_mask)
        if self.leak.ema >= 0.25 and self.leak.last_mask is not None:
            # liquid spreading on the deck moves at its edge; that belongs to the leak being reported
            explained = cv2.bitwise_or(explained, cv2.dilate(self.leak.last_mask, _K7, iterations=2))
        if exclude_px:
            explained = explained.copy()
            fh, fw = explained.shape
            for x, y, w, h in exclude_px:
                px, py = int(0.2 * w) + 6, int(0.1 * h) + 6  # limbs, shadow and the outline lag behind the box
                explained[max(0, int(y) - py):min(fh, int(y + h) + py), max(0, int(x) - px):min(fw, int(x + w) + px)] = 255
        size, box = MotionModel.residual_size(ctx, explained)
        return self.persistence.setdefault(key, Persistence()).update(size, ctx.dt), box


def motion_inside(motion_mask: np.ndarray, box_px) -> float:
    """Fraction of a pixel box that is moving."""
    if box_px is None:
        return 0.0
    x, y, w, h = (int(v) for v in box_px)
    patch = motion_mask[max(0, y):y + h, max(0, x):x + w]
    return float(np.count_nonzero(patch)) / patch.size if patch.size else 0.0
