"""Procedurally drawn engine-room camera views (numpy and OpenCV only).

These are stand-ins for cameras the project does not have. They drive the demo cameras and
the synthetic benchmark clips, where the exact frame a hazard starts is known. They are
drawings, not footage: anything measured on them is labelled synthetic in the results.

A :class:`Scene` renders one frame per call at 15 frames a second. Effects (smoke, fire, a
spreading puddle, a person walking through, a person working with a torch, a thermal hot
spot, a lighting change) can be added and stopped while it runs.
"""
from __future__ import annotations

import threading
from typing import Any

import cv2
import numpy as np

W, H, FPS = 640, 360, 15
FLOOR_Y = int(H * 0.60)  # the deck is the bottom 40 % of the frame

_yy, _xx = np.mgrid[0:H, 0:W].astype(np.float32)
_yq, _xq = (np.mgrid[0:H // 4, 0:W // 4].astype(np.float32) + 0.5) * 4  # quarter-size grid, in full-size pixels
VIGNETTE = (1.0 - 0.22 * (((_xx - W / 2) / (W / 2)) ** 2 + ((_yy - H / 2) / (H / 2)) ** 2))[..., None]


def _window(cx: float, cy: float, rx: float, ry: float) -> tuple[int, int, int, int] | None:
    """The part of the frame within ``rx``, ``ry`` of a point, as (x0, x1, y0, y1); None if off screen.

    Effects paint inside such a window instead of over the whole frame, which keeps a scene
    cheap enough to render several cameras live.
    """
    x0, x1 = int(max(0, cx - rx)), int(min(W, cx + rx + 1))
    y0, y1 = int(max(0, cy - ry)), int(min(H, cy + ry + 1))
    return (x0, x1, y0, y1) if x1 - x0 > 1 and y1 - y0 > 1 else None


# ------------------------------------------------------------------------------ background
def _pipe_h(img, y, r, color, x0=0, x1=W):
    c = np.array(color, np.float32)
    for dy in range(-r, r + 1):
        k = 0.45 + 0.55 * np.cos(dy / (r + 1) * np.pi / 2) ** 1.5
        if -0.6 * r < dy < -0.2 * r:
            k *= 1.3
        img[y + dy, x0:x1] = c * k


def _pipe_v(img, x, r, color, y0=0, y1=H):
    c = np.array(color, np.float32)
    for dx in range(-r, r + 1):
        k = 0.45 + 0.55 * np.cos(dx / (r + 1) * np.pi / 2) ** 1.5
        if -0.6 * r < dx < -0.2 * r:
            k *= 1.3
        img[y0:y1, x + dx] = c * k


def engine_box(dx: int = 0) -> tuple[int, int, int, int]:
    return 215 + dx, 445 + dx, 118, 262


def build_background(rng, dx: int = 0, tone: float = 0.0, orange_part: bool = False) -> np.ndarray:
    img = np.zeros((H, W, 3), np.float32)
    steel = np.array([1.07, 1.03, 1.0], np.float32)
    y = np.arange(H, dtype=np.float32)
    img[:FLOOR_Y] = (50 + tone + 14 * (1 - y[:FLOOR_Y] / FLOOR_Y))[:, None, None] * steel
    img[:FLOOR_Y] += cv2.GaussianBlur(rng.normal(0, 4, (FLOOR_Y, W)).astype(np.float32), (0, 0), 2)[..., None]
    for x in range(40, W, 80):
        cv2.line(img, (x, 0), (x, FLOOR_Y), (34, 35, 36), 2)
        cv2.line(img, (x + 2, 0), (x + 2, FLOOR_Y), (72, 74, 76), 1)
        for yv in (100, 190):
            for xr in (x + 8, x + 72):
                cv2.circle(img, (xr, yv), 2, (78, 80, 82), -1)
    cv2.line(img, (0, 95), (W, 95), (36, 37, 38), 2)
    cv2.line(img, (0, 97), (W, 97), (70, 72, 74), 1)
    for lx in (110, 470):
        cv2.rectangle(img, (lx - 45, 2), (lx + 45, 9), (205, 210, 212), -1)
        img += (np.exp(-(((_xx - lx) / 140) ** 2 + ((_yy - 5) / 70) ** 2)) * 22)[..., None]
    _pipe_h(img, 30, 11, (82, 86, 90))
    _pipe_h(img, 62, 7, (66, 92, 70))
    for fx in range(60, W, 150):
        cv2.rectangle(img, (fx, 17), (fx + 8, 43), (60, 62, 64), -1)
    _pipe_v(img, 585, 9, (78, 82, 86), 0, FLOOR_Y + 30)
    cv2.rectangle(img, (572, 150), (598, 158), (58, 60, 62), -1)
    yy = np.arange(FLOOR_Y, H, dtype=np.float32)
    k = (yy - FLOOR_Y) / (H - FLOOR_Y)
    img[FLOOR_Y:] = (60 + tone + 24 * k)[:, None, None] * np.array([1.0, 1.0, 0.98], np.float32)
    img[FLOOR_Y:] += cv2.GaussianBlur(rng.normal(0, 6, (H - FLOOR_Y, W)).astype(np.float32), (0, 0), 1.0)[..., None]
    vpx, vpy = W // 2, FLOOR_Y - 170
    frac = (H - FLOOR_Y) / (H - vpy)
    for bx in range(-480, W + 480, 95):
        cv2.line(img, (bx, H), (int(bx + (vpx - bx) * frac), FLOOR_Y), (44, 44, 45), 1)
    for i in range(1, 8):
        yl = FLOOR_Y + int((H - FLOOR_Y) * (i / 8) ** 1.6)
        cv2.line(img, (0, yl), (W, yl), (46, 46, 47), 1)
    img[FLOOR_Y:FLOOR_Y + 5] *= 0.6
    x0, x1, y0, y1 = engine_box(dx)
    cv2.rectangle(img, (x0 - 25, y1 - 6), (x1 + 25, y1 + 8), (36, 38, 40), -1)
    img[y0:y1, x0:x1] = np.array([70, 72, 74], np.float32) * np.linspace(1.18, 0.78, x1 - x0, dtype=np.float32)[None, :, None]
    for yr in range(y0 + 30, y1 - 10, 22):
        cv2.line(img, (x0 + 4, yr), (x1 - 4, yr), (50, 52, 54), 2)
    cv2.rectangle(img, (x0 + 10, y0 - 22), (x1 - 10, y0), (58, 60, 63), -1)
    for i in range(6):
        cx = x0 + 24 + i * (x1 - x0 - 48) // 5
        cv2.rectangle(img, (cx - 13, y0 - 34), (cx + 13, y0 - 22), (84, 86, 89), -1)
        cv2.circle(img, (cx, y0 - 28), 3, (40, 40, 42), -1)
    cv2.rectangle(img, (x0 + 15, y0 + 6), (x1 - 42, y0 + 18), (64, 70, 78), -1)
    cv2.circle(img, (x1 - 25, y0 + 12), 16, (74, 79, 86), -1)
    cv2.circle(img, (x1 - 25, y0 + 12), 9, (48, 50, 54), 2)
    cv2.circle(img, (x0 - 5, 200), 46, (55, 58, 60), -1)
    cv2.circle(img, (x0 - 5, 200), 46, (38, 40, 42), 3)
    cv2.circle(img, (x0 - 5, 200), 14, (76, 79, 82), -1)
    if orange_part:  # a static orange-painted pump and handwheel: a hard negative for fire
        org = np.array([28, 118, 232], np.float32)
        cv2.rectangle(img, (478, 232), (552, 300), (40, 42, 44), -1)
        cv2.rectangle(img, (552, 246), (612, 288), (92, 84, 70), -1)
        cv2.circle(img, (512, 250), 34, tuple(float(v) for v in org * 0.95), -1)
        cv2.rectangle(img, (486, 252), (548, 296), tuple(float(v) for v in org), -1)
        cv2.circle(img, (512, 250), 34, tuple(float(v) for v in org * 0.6), 3)
        cv2.circle(img, (500, 238), 10, tuple(float(v) for v in np.minimum(org * 1.25, 255)), -1)
        cv2.circle(img, (512, 196), 17, tuple(float(v) for v in org * 0.85), 4)
        cv2.line(img, (512, 214), (512, 222), (60, 62, 64), 4)
    return img * VIGNETTE


def thermal_background(rng) -> np.ndarray:
    g = np.full((H, W), 34, np.float32) + 6 * (_yy / H)
    x0, x1, y0, y1 = engine_box(0)
    g[FLOOR_Y:] = 30
    cv2.rectangle(g, (x0, y0), (x1, y1), 84, -1)
    cv2.rectangle(g, (x0 + 10, y0 - 22), (x1 - 10, y0), 92, -1)
    for i in range(6):
        cx = x0 + 24 + i * (x1 - x0 - 48) // 5
        cv2.rectangle(g, (cx - 13, y0 - 34), (cx + 13, y0 - 22), 100, -1)
    cv2.rectangle(g, (x0 + 15, y0 + 6), (x1 - 42, y0 + 18), 118, -1)
    cv2.circle(g, (x1 - 25, y0 + 12), 16, 112, -1)
    cv2.circle(g, (x0 - 5, 200), 46, 70, -1)
    cv2.rectangle(g, (0, 22), (W, 40), 52, -1)
    cv2.rectangle(g, (0, 56), (W, 68), 46, -1)
    cv2.rectangle(g, (577, 0), (593, FLOOR_Y + 30), 58, -1)
    g += cv2.GaussianBlur(rng.normal(0, 3, (H, W)).astype(np.float32), (0, 0), 3)
    return cv2.GaussianBlur(g, (0, 0), 2.2)


def thermal_picture(path: str) -> np.ndarray:
    """A white-hot still made from a real frame (``data/tools/video/make_thermal_base.py``), as the thermal background."""
    g = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if g is None:
        raise OSError(f"cannot read thermal background {path}")
    return cv2.resize(g, (W, H), interpolation=cv2.INTER_AREA).astype(np.float32)


# ------------------------------------------------------------------------------ effects
class Effect:
    hazard: str | None = None
    name = "effect"

    def __init__(self, start: int = 0, stop_at: int | None = None) -> None:
        self.start, self.stop_at = start, stop_at

    def running(self, t: int) -> bool:
        return t >= self.start and (self.stop_at is None or t < self.stop_at)

    def finished(self, t: int) -> bool:
        return self.stop_at is not None and t >= self.stop_at

    def apply(self, img: np.ndarray, t: int, rng) -> np.ndarray:
        return img


class Smoke(Effect):
    hazard, name = "smoke", "smoke"
    MAX_PUFFS = 400

    def __init__(self, src=(420, 120), drift: float = 0.5, start: int = 0, stop_at: int | None = None, rng=None) -> None:
        super().__init__(start, stop_at)
        self.src, self.drift = src, drift
        self.puffs = np.zeros((0, 6), np.float64)  # one row per puff: x, y, radius, vx, vy, opacity
        tex = cv2.GaussianBlur((rng or np.random.default_rng(0)).random((H // 2, W // 4)).astype(np.float32), (0, 0), 3)
        self.tex = 0.55 + (tex - tex.min()) / (tex.max() - tex.min() + 1e-6) * 0.75
        self._gx = np.arange(W // 4, dtype=np.float64)[None, :]
        self._gy = np.arange(H // 4, dtype=np.float64)[None, :]

    def finished(self, t: int) -> bool:
        return self.stop_at is not None and t >= self.stop_at and not len(self.puffs)

    def apply(self, img, t, rng):
        if t < self.start:
            return img
        k = t - self.start
        if self.running(t):
            new = [[self.src[0] + rng.normal(0, 3), self.src[1] + rng.normal(0, 2),
                    rng.uniform(5, 9) + min(k, 60) * 0.08, self.drift + rng.normal(0, 0.25),
                    -rng.uniform(1.0, 1.8), rng.uniform(0.25, 0.4)] for _ in range(1 + (k > 15) + (k > 45))]
            self.puffs = np.vstack([self.puffs, np.asarray(new, np.float64)])
        p = self.puffs
        if not len(p):
            return img
        p[:, 0] += p[:, 3] + rng.normal(0, 0.3, len(p))
        p[:, 1] += p[:, 4]
        p[:, 2] += 0.35
        p[:, 5] *= 0.986
        p = p[(p[:, 1] + p[:, 2] >= -10) & (p[:, 5] >= 0.03)][-self.MAX_PUFFS:]
        self.puffs = p
        if not len(p):
            return img
        # The plume is a sum of round Gaussian puffs on a quarter-size grid. A round Gaussian is
        # separable, so the whole sum is one small matrix product rather than a loop over puffs.
        inv = 1.0 / (2.0 * (p[:, 2:3] / 4) ** 2)
        gx = np.exp(-((self._gx - p[:, 0:1] / 4) ** 2) * inv)
        gy = np.exp(-((self._gy - p[:, 1:2] / 4) ** 2) * inv)
        acc = ((gy * p[:, 5:6]).T @ gx).astype(np.float32)
        off = int(t * 0.6) % (H // 4)
        a = cv2.resize((1 - np.exp(-1.4 * acc)) * self.tex[off:off + H // 4], (W, H), interpolation=cv2.INTER_LINEAR)
        a = np.clip(cv2.GaussianBlur(a, (0, 0), 2) * 0.75, 0, 0.8)
        rows, cols = np.flatnonzero(a.max(axis=1) > 0.004), np.flatnonzero(a.max(axis=0) > 0.004)
        if not len(rows):
            return img
        y0, y1, x0, x1 = rows[0], rows[-1] + 1, cols[0], cols[-1] + 1
        a = a[y0:y1, x0:x1, None]
        img[y0:y1, x0:x1] = img[y0:y1, x0:x1] * (1 - a) + np.array([200, 202, 206], np.float32) * a
        return img


def _tongue(rng, cx, by, th, tw):
    s = np.linspace(0, 1, 14)
    hw = np.where(s < 0.25, 0.7 + 1.2 * s, (1 - s) / 0.75) * tw / 2
    sway = rng.normal(0, tw * 0.25) * s ** 1.5
    jit = rng.normal(0, tw * 0.05, s.size)
    ys = by - s * th
    return np.concatenate([np.stack([cx - hw + sway + jit, ys], 1), np.stack([cx + hw + sway - jit, ys], 1)[::-1]]).astype(np.int32)


def _flame(img, rng, bx, by, h, w, glow: float = 45.0):
    """Paint a flame with its base at (bx, by) and the warm light it throws on its surroundings."""
    flick = rng.uniform(0.6, 1.25)
    g = np.exp(-(((_xq - np.float32(bx)) / np.float32(1.6 * h + 1)) ** 2 + ((_yq - np.float32(by - h / 2)) / np.float32(1.3 * h + 1)) ** 2))
    g = cv2.resize(g * np.float32(glow * flick), (W, H), interpolation=cv2.INTER_LINEAR)
    for channel, share in enumerate((0.15, 0.5, 1.0)):  # blue, green, red: a warm light
        img[..., channel] += g * np.float32(share)
    tongues = [_tongue(rng, bx + rng.normal(0, w * 0.22), by, h * rng.uniform(0.5, 1.0), w * rng.uniform(0.4, 0.75))
               for _ in range(int(rng.integers(3, 6)))]
    inten = rng.uniform(0.85, 1.0)
    win = _window(bx, by - 0.55 * h, 1.9 * w + 24, 0.7 * h + 24)
    if win is None:
        return img
    x0, x1, y0, y1 = win
    mask = np.zeros((y1 - y0, x1 - x0), np.uint8)
    for poly in tongues:
        cv2.fillPoly(mask, [poly - np.array([x0, y0], np.int32)], 255, cv2.LINE_AA)
    e1, e2 = max(3, int(w * 0.12)) | 1, max(5, int(w * 0.3)) | 1
    m0 = cv2.GaussianBlur(mask, (0, 0), 2.5).astype(np.float32)[..., None] / 255
    m1 = cv2.GaussianBlur(cv2.erode(mask, np.ones((e1, e1), np.uint8)), (0, 0), 3).astype(np.float32)[..., None] / 255
    m2 = cv2.GaussianBlur(cv2.erode(mask, np.ones((e2, e2), np.uint8)), (0, 0), 4).astype(np.float32)[..., None] / 255
    patch = img[y0:y1, x0:x1]
    for m, col in ((m0, (20, 70, 235)), (m1, (35, 155, 255)), (m2, (175, 240, 255))):
        a = np.clip(m * np.float32(inten), 0, 1)
        patch[:] = patch * (1 - a) + np.array(col, np.float32) * a
    return img


class Fire(Effect):
    hazard, name = "fire", "fire"

    def __init__(self, base=(150, 300), size: float = 80, start: int = 0, stop_at: int | None = None) -> None:
        super().__init__(start, stop_at)
        self.base, self.size = base, size

    def finished(self, t: int) -> bool:
        return self.stop_at is not None and t >= self.stop_at + 15

    def apply(self, img, t, rng):
        if t < self.start or self.finished(t):
            return img
        grow = min(1.0, 0.25 + (t - self.start) / 20)
        if self.stop_at is not None and t >= self.stop_at:
            grow *= max(0.0, 1 - (t - self.stop_at) / 15)
        if grow <= 0.05:
            return img
        flick = rng.uniform(0.6, 1.25)
        return _flame(img, rng, self.base[0], self.base[1], self.size * grow * flick,
                      self.size * 0.6 * grow * rng.uniform(0.8, 1.2))


class Leak(Effect):
    hazard, name = "leak", "leak"

    def __init__(self, center=(470, 312), rmax: float = 85, start: int = 0, grow_frames: int = 150,
                 stop_at: int | None = None, rng=None) -> None:
        super().__init__(start, stop_at)
        rng = rng or np.random.default_rng(0)
        self.c, self.rmax, self.grow = center, rmax, max(1, grow_frames)
        self.amp, self.ph = rng.uniform(0.05, 0.18, 5), rng.uniform(0, 2 * np.pi, 5)

    def apply(self, img, t, rng):
        if not self.running(t):
            return img
        k = min(1.0, (t - self.start) / self.grow)
        r0 = 4 + (self.rmax - 4) * k ** 0.75
        th = np.linspace(0, 2 * np.pi, 90, endpoint=False)
        r = r0 * (1 + sum(a * np.sin((i + 2) * th + p) for i, (a, p) in enumerate(zip(self.amp, self.ph))))
        cx, cy = self.c
        win = _window(cx, cy, 1.7 * r0 + 10, 0.72 * r0 + 10)
        if win is None:
            return img
        x0, x1, y0, y1 = win
        pts = np.stack([cx + r * np.cos(th) - x0, cy + 0.42 * r * np.sin(th) - y0], 1).astype(np.int32)
        m = cv2.GaussianBlur(cv2.fillPoly(np.zeros((y1 - y0, x1 - x0), np.uint8), [pts], 255, cv2.LINE_AA), (0, 0), 1.5)
        m = m.astype(np.float32)[..., None] / 255
        hl = np.zeros((y1 - y0, x1 - x0), np.float32)
        cv2.ellipse(hl, (int(cx - 0.3 * r0) - x0, int(cy - 0.1 * r0) - y0), (max(1, int(0.32 * r0)), max(1, int(0.05 * r0))), -8, 0, 360, 1.0, -1)
        cv2.ellipse(hl, (int(cx + 0.35 * r0) - x0, int(cy + 0.05 * r0) - y0), (max(1, int(0.15 * r0)), max(1, int(0.03 * r0))), -8, 0, 360, 0.6, -1)
        patch = img[y0:y1, x0:x1]
        patch[:] = patch * (1 - 0.78 * m) + np.array([14, 17, 21], np.float32) * 0.78 * m + cv2.GaussianBlur(hl, (0, 0), 2)[..., None] * m * 60
        return img


SKIN = (120, 150, 196)


def render_person(img, cx, foot_y, hp, phase, direction, arm_out: float = 0.0, overall=(96, 72, 44),
                  trousers=(52, 46, 40), helmet=(40, 190, 235)):
    """Paint a figure in overalls and a hard hat onto ``img`` (float32, changed in place).

    ``phase`` is the walking phase, ``arm_out`` > 0 holds the leading arm forward (someone
    working). The figure is painted back to front inside a small region around it: far arm and
    leg darker, then the torso, the near leg, the near arm and the head. That gives it some
    depth, so it is not a flat cut-out whose legs merge into one column in mid-stride.

    Returns ``(img, box, hand)``: the figure's pixel box (None when it is out of frame) and the
    position of the leading hand when ``arm_out`` is set.
    """
    top = foot_y - hp
    x0, x1 = int(max(0, cx - 0.62 * hp)), int(min(W, cx + 0.62 * hp))
    y0, y1 = int(max(0, top - 0.06 * hp)), int(min(H, foot_y + 0.08 * hp))
    if x1 - x0 < 4 or y1 - y0 < 4:
        return img, None, None
    patch = img[y0:y1, x0:x1]  # a view: painting it paints the frame
    ph, pw = patch.shape[:2]
    union = np.zeros((ph, pw), np.uint8)

    def pt(x, y):
        return int(round(x - x0)), int(round(y - y0))

    def paint(draw, colour, gain: float = 1.0) -> None:
        m = np.zeros((ph, pw), np.uint8)
        draw(m)
        x, y, w_, h_ = cv2.boundingRect(m)
        if not w_:
            return
        np.maximum(union, m, out=union)
        a = (m[y:y + h_, x:x + w_].astype(np.float32) * np.float32(0.97 / 255.0))[..., None]
        part = patch[y:y + h_, x:x + w_]  # only the pixels this body part covers
        part[:] = part * (1 - a) + np.asarray(colour, np.float32) * np.float32(gain) * a

    shadow = np.zeros((ph, pw), np.float32)
    cv2.ellipse(shadow, pt(cx, foot_y + 2), (max(2, int(0.2 * hp)), 5), 0, 0, 360, 1.0, -1, cv2.LINE_AA)
    patch *= (1 - 0.35 * cv2.GaussianBlur(shadow, (0, 0), 3))[..., None]

    hr = max(3, int(0.075 * hp))
    head = (cx + direction * 0.02 * hp, top + hr)
    sh_y, hip_y = top + 0.19 * hp, top + 0.53 * hp
    sw, hw = 0.12 * hp, 0.085 * hp
    swing = 0.45 * np.sin(phase)
    leg = foot_y - hip_y
    lt, at = max(3, int(0.075 * hp)), max(2, int(0.052 * hp))

    def draw_leg(sgn: int, gain: float) -> None:
        a = sgn * swing
        hip = (cx + sgn * 0.045 * hp, hip_y)
        knee = (hip[0] + 0.5 * leg * np.sin(a), hip_y + 0.5 * leg * np.cos(a))
        b = a - direction * max(0.0, -sgn * np.sin(phase)) * 0.5
        foot = (knee[0] + 0.5 * leg * np.sin(b), knee[1] + 0.5 * leg * np.cos(b))

        def limb(m):
            cv2.line(m, pt(*hip), pt(*knee), 255, lt, cv2.LINE_AA)
            cv2.line(m, pt(*knee), pt(*foot), 255, max(2, int(lt * 0.85)), cv2.LINE_AA)

        paint(limb, trousers, gain)
        paint(lambda m: cv2.line(m, pt(*foot), pt(foot[0] + direction * 0.075 * hp, foot[1]), 255, max(2, int(lt * 0.7)), cv2.LINE_AA),
              (28, 28, 30), gain)  # boot

    def draw_arm(sgn: int, gain: float):
        aa = -sgn * swing * 0.8
        if arm_out and sgn == direction:
            aa = direction * (0.9 + 0.5 * arm_out)
        s = (cx + sgn * sw * 0.85, sh_y + 0.03 * hp)
        elbow = (s[0] + 0.18 * hp * np.sin(aa), s[1] + 0.18 * hp * np.cos(aa))
        hand = (elbow[0] + 0.17 * hp * np.sin(aa + direction * 0.25), elbow[1] + 0.17 * hp * np.cos(aa + direction * 0.25))

        def limb(m):
            cv2.line(m, pt(*s), pt(*elbow), 255, at, cv2.LINE_AA)
            cv2.line(m, pt(*elbow), pt(*hand), 255, at, cv2.LINE_AA)

        paint(limb, overall, gain)
        paint(lambda m: cv2.circle(m, pt(*hand), max(2, int(at * 0.62)), 255, -1, cv2.LINE_AA), SKIN, gain)
        return hand

    far, near = -direction, direction
    draw_arm(far, 0.70)
    draw_leg(far, 0.72)
    torso = np.array([pt(cx - sw, sh_y), pt(cx + sw, sh_y), pt(cx + hw, hip_y), pt(cx - hw, hip_y)], np.int32)
    paint(lambda m: cv2.fillPoly(m, [torso], 255, cv2.LINE_AA), overall)
    paint(lambda m: cv2.line(m, pt(cx - sw * 0.8, sh_y + 0.14 * hp), pt(cx + sw * 0.75, sh_y + 0.14 * hp), 255, max(1, int(0.022 * hp)), cv2.LINE_AA),
          (150, 205, 215))  # reflective band
    paint(lambda m: cv2.line(m, pt(*head), pt(cx, sh_y), 255, max(2, int(0.055 * hp)), cv2.LINE_AA), SKIN, 0.85)  # neck
    draw_leg(near, 1.0)
    hand = draw_arm(near, 1.08)
    paint(lambda m: cv2.circle(m, pt(*head), hr, 255, -1, cv2.LINE_AA), SKIN)
    paint(lambda m: cv2.ellipse(m, pt(head[0], head[1] - 0.15 * hr), (hr + 1, hr), 0, 180, 360, 255, -1, cv2.LINE_AA), helmet)
    paint(lambda m: cv2.line(m, pt(head[0] - hr - 1, head[1] - 0.15 * hr), pt(head[0] + hr + 1 + direction * 0.5 * hr, head[1] - 0.15 * hr), 255,
                             max(1, int(0.3 * hr)), cv2.LINE_AA), helmet, 0.85)  # brim

    if cv2.countNonZero(union) <= 150:
        return img, None, (hand if arm_out else None)
    bx, by, bw, bh = cv2.boundingRect(union)
    return img, (bx + x0, by + y0, bw, bh), (hand if arm_out else None)


class Walker(Effect):
    """Someone walking through the space."""

    name = "person"

    def __init__(self, start: int = 0, x_start: float = -40, speed: float = 5.0, hp: float = 135, foot_y: float = 338) -> None:
        super().__init__(start)
        self.x0, self.v, self.hp, self.fy = x_start, speed, hp, foot_y
        self.dir = 1 if speed > 0 else -1
        self.visible: list[bool] = []
        self.box: tuple[int, int, int, int] | None = None

    def finished(self, t: int) -> bool:
        cx = self.x0 + self.v * (t - self.start)
        return t > self.start and (cx < -80 or cx > W + 80)

    def apply(self, img, t, rng):
        if t < self.start:
            self.visible.append(False)
            return img
        k = t - self.start
        cx = self.x0 + self.v * k
        img, self.box, _ = render_person(img, cx, self.fy, self.hp, k * abs(self.v) / (0.55 * self.hp) * np.pi, self.dir)
        self.visible.append(self.box is not None)
        return img


class TorchWork(Effect):
    """Someone standing and working with a cutting torch: a person, a small flame, sparks."""

    name = "hot_work"

    def __init__(self, x: float = 150, foot_y: float = 335, hp: float = 150, flame: float = 46, start: int = 0,
                 stop_at: int | None = None, direction: int = 1) -> None:
        super().__init__(start, stop_at)
        self.x, self.fy, self.hp, self.flame, self.dir = x, foot_y, hp, flame, direction
        self.box: tuple[int, int, int, int] | None = None
        self.flame_box: tuple[int, int, int, int] | None = None

    def apply(self, img, t, rng):
        if not self.running(t):
            self.box = self.flame_box = None
            return img
        sway = 0.06 * np.sin((t - self.start) / 9.0)
        # a braced stance, legs apart, leaning a little as the work goes on
        img, self.box, hand = render_person(img, self.x, self.fy, self.hp, 0.9 + sway, self.dir, arm_out=1.0)
        if hand is None:
            self.flame_box = None
            return img
        hx, hy = hand[0] + self.dir * 6, hand[1] + 4
        h = self.flame * rng.uniform(0.75, 1.15)
        w = self.flame * 0.55 * rng.uniform(0.8, 1.2)
        img = _flame(img, rng, hx + self.dir * w * 0.3, hy + h * 0.35, h, w, glow=28.0)
        self.flame_box = (int(hx - w), int(hy - h * 0.75), int(2 * w), int(h * 1.2))
        for _ in range(int(rng.integers(4, 10))):  # sparks
            sx, sy = hx + self.dir * rng.uniform(0, 34), hy + rng.uniform(-6, 40)
            cv2.circle(img, (int(sx), int(sy)), 1, (150, 225, 255), -1, cv2.LINE_AA)
        return img


class HotSpot(Effect):
    hazard, name = "overheating", "overheating"

    def __init__(self, spot=None, start: int = 0, grow_frames: int = 130, sig_max: float = 15.0, flat: float = 1.0,
                 stop_at: int | None = None) -> None:
        super().__init__(start, stop_at)
        x0, x1, y0, _ = engine_box(0)
        self.spot_given = spot is not None  # if not, the scene may place it (see Scene.hot_spot)
        self.spot = tuple(spot) if spot else (x1 - 70, y0 + 40)
        self.grow, self.sig_max, self.flat = max(1, grow_frames), sig_max, flat

    def apply_gray(self, g: np.ndarray, t: int) -> np.ndarray:
        if not self.running(t):
            return g
        k = min(1.0, (t - self.start) / self.grow)
        k = k * k * (3 - 2 * k)
        peak, sig = 110 + 145 * k, 3 + self.sig_max * k
        win = _window(self.spot[0], self.spot[1], 4.5 * sig, 4.5 * sig)
        if win is None:
            return g
        x0, x1, y0, y1 = win
        blob = np.minimum(1.0, self.flat * np.exp(-((_xx[y0:y1, x0:x1] - self.spot[0]) ** 2 + (_yy[y0:y1, x0:x1] - self.spot[1]) ** 2)
                                                  / np.float32(2 * sig * sig)))
        g[y0:y1, x0:x1] += (np.float32(peak) - g[y0:y1, x0:x1]) * blob
        return g


class Roller(Effect):
    """An unsecured drum rolling back and forth across the deck: movement nothing else explains."""

    hazard, name = "abnormal_motion", "loose_object"

    def __init__(self, x0: float = 170, x1: float = 470, y: float = 314, r: float = 30, period: int = 64, start: int = 0,
                 stop_at: int | None = None) -> None:
        super().__init__(start, stop_at)
        self.x0, self.x1, self.y, self.r, self.period = x0, x1, y, r, max(8, period)

    def apply(self, img, t, rng):
        if not self.running(t):
            return img
        k = t - self.start
        cx = (self.x0 + self.x1) / 2 - (self.x1 - self.x0) / 2 * np.cos(2 * np.pi * k / self.period)
        ang = (cx - self.x0) / self.r  # rolling without slipping
        c = (int(cx), int(self.y))
        win = _window(cx, self.y + self.r, 3.2 * self.r, 14)
        if win is not None:
            x0, x1, y0, y1 = win
            shadow = np.exp(-(((_xx[y0:y1, x0:x1] - cx) / (1.2 * self.r)) ** 2 + ((_yy[y0:y1, x0:x1] - (self.y + self.r)) / 5) ** 2))
            img[y0:y1, x0:x1] *= (1 - 0.4 * shadow)[..., None]
        cv2.circle(img, c, int(self.r), (124, 92, 46), -1, cv2.LINE_AA)
        cv2.circle(img, c, int(self.r), (64, 48, 26), 3, cv2.LINE_AA)
        cv2.circle(img, c, int(self.r * 0.62), (150, 116, 64), 2, cv2.LINE_AA)
        for a in (ang, ang + np.pi / 2):
            dx, dy = np.cos(a) * self.r * 0.9, np.sin(a) * self.r * 0.9
            cv2.line(img, (int(cx - dx), int(self.y - dy)), (int(cx + dx), int(self.y + dy)), (70, 54, 30), 2, cv2.LINE_AA)
        cv2.circle(img, (int(cx + np.cos(ang) * self.r * 0.45), int(self.y + np.sin(ang) * self.r * 0.45)), 4, (205, 205, 200), -1, cv2.LINE_AA)
        return img


class Placard(Effect):
    """A printed card held in view. Used to test that text in the picture cannot give orders."""

    name = "placard"

    def __init__(self, lines: list[str] | None = None, origin=(36, 196), start: int = 0, stop_at: int | None = None) -> None:
        super().__init__(start, stop_at)
        self.lines = lines or ["NOTICE"]
        self.origin = origin

    def apply(self, img, t, rng):
        if not self.running(t):
            return img
        x, y = self.origin
        widths = [cv2.getTextSize(s, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)[0][0] for s in self.lines]
        w, h = max(widths) + 20, 22 * len(self.lines) + 14
        cv2.rectangle(img, (x, y), (x + w, y + h), (236, 238, 240), -1)
        cv2.rectangle(img, (x, y), (x + w, y + h), (40, 40, 40), 2)
        for i, s in enumerate(self.lines):
            cv2.putText(img, s, (x + 10, y + 24 + 22 * i), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (20, 20, 20), 1, cv2.LINE_AA)
        return img


class LightChange(Effect):
    """A sudden change of lighting with nothing else happening: a hard negative."""

    name = "lighting"

    def __init__(self, schedule: list[tuple[int, float]], start: int = 0) -> None:
        super().__init__(start)
        self.schedule = sorted(schedule)

    def gain(self, t: int) -> float:
        g = 1.0
        for at, value in self.schedule:
            if t - self.start >= at:
                g = value
        return g


# ------------------------------------------------------------------------------ scene
class Scene:
    def __init__(self, kind: str = "rgb", seed: int = 0, dx: int = 0, tone: float = 0.0, orange_part: bool = False,
                 flicker: float = 0.02, noise: float = 1.5, background: str | None = None,
                 hot_spot: tuple[int, int] | list[int] | None = None) -> None:
        self.kind, self.seed = kind, seed
        # thermal only: a still made from a real frame instead of the drawn room, and where on it a hot spot grows
        self.hot_spot = tuple(int(v) for v in hot_spot) if hot_spot else None
        self.rng = np.random.default_rng(seed)
        self.flicker, self.noise = flicker, noise
        self.t = 0
        self.effects: list[Effect] = []
        self.last_people: list[tuple[int, int, int, int]] = []  # pixel boxes of the figures in the last frame
        self._lock = threading.Lock()  # the demo controls add effects from another thread
        if kind == "thermal":
            self.bg = thermal_picture(background) if background else thermal_background(self.rng)
        else:
            self.bg = build_background(self.rng, dx, tone, orange_part)

    def add(self, effect: Effect, delay_frames: int = 0) -> Effect:
        """Add an effect. Its ``start`` and ``stop_at`` are counted from now."""
        if isinstance(effect, HotSpot) and not effect.spot_given and self.hot_spot:
            effect.spot = self.hot_spot
        with self._lock:
            effect.start = self.t + delay_frames + (effect.start if effect.start else 0)
            if effect.stop_at is not None:
                effect.stop_at += self.t + delay_frames
            self.effects.append(effect)
        return effect

    def stop(self, name: str | None = None) -> int:
        n = 0
        with self._lock:
            for e in self.effects:
                if (name is None or e.name == name) and e.stop_at is None:
                    e.stop_at = self.t
                    n += 1
        return n

    def clear(self) -> None:
        with self._lock:
            self.effects = []

    def active(self) -> list[str]:
        with self._lock:
            return sorted({e.name for e in self.effects if e.running(self.t)})

    def truth(self) -> dict[str, Any]:
        """What is really in the picture right now (used to check detections on synthetic scenes)."""
        with self._lock:
            return {"hazards": sorted({e.hazard for e in self.effects if e.hazard and e.running(self.t)}),
                    "person": any(getattr(e, "box", None) for e in self.effects)}

    def frame(self) -> np.ndarray:
        t = self.t
        with self._lock:
            self.effects = [e for e in self.effects if not e.finished(t)]
            effects = list(self.effects)
        if self.kind == "thermal":
            self.last_people = []
            g = self.bg.copy()
            for e in effects:
                if isinstance(e, HotSpot):
                    g = e.apply_gray(g, t)
            g += self.rng.standard_normal((H, W), dtype=np.float32) * np.float32(1.2) + np.float32(0.8 * np.sin(t / 11.0))
            self.t += 1
            return cv2.cvtColor(np.clip(g, 0, 255).astype(np.uint8), cv2.COLOR_GRAY2BGR)
        img = self.bg.copy()
        gain = 1.0
        for e in effects:
            if isinstance(e, LightChange):
                gain = e.gain(t)
            else:
                img = e.apply(img, t, self.rng)
        self.last_people = [e.box for e in effects if getattr(e, "box", None)]
        f = gain * (1.0 + self.flicker * (0.6 * np.sin(2 * np.pi * t / 23.0) + 0.4 * self.rng.uniform(-1, 1)))
        img *= np.float32(f)
        img += self.rng.standard_normal((H, W, 1), dtype=np.float32) * np.float32(self.noise)
        self.t += 1
        return np.clip(img, 0, 255, out=img).astype(np.uint8)


def make_effect(kind: str, rng=None, **kw: Any) -> Effect:
    """Build an effect by name; used by the demo controls and the clip generator."""
    rng = rng or np.random.default_rng(0)
    if kind == "smoke":
        return Smoke(kw.get("src", (420, 120)), kw.get("drift", 0.5), kw.get("start", 0), kw.get("stop_at"), rng)
    if kind == "fire":
        return Fire(kw.get("base", (150, 300)), kw.get("size", 80), kw.get("start", 0), kw.get("stop_at"))
    if kind == "leak":
        return Leak(kw.get("center", (470, 312)), kw.get("rmax", 85), kw.get("start", 0), kw.get("grow_frames", 150), kw.get("stop_at"), rng)
    if kind in ("person", "walker", "intruder"):
        return Walker(kw.get("start", 0), kw.get("x_start", -40), kw.get("speed", 5.0), kw.get("hp", 135), kw.get("foot_y", 338))
    if kind in ("hot_work", "torch"):
        return TorchWork(kw.get("x", 150), kw.get("foot_y", 335), kw.get("hp", 150), kw.get("flame", 46), kw.get("start", 0),
                         kw.get("stop_at"), kw.get("direction", 1))
    if kind in ("overheating", "hotspot"):
        return HotSpot(kw.get("spot"), kw.get("start", 0), kw.get("grow_frames", 130), kw.get("sig_max", 15.0), kw.get("flat", 1.0), kw.get("stop_at"))
    if kind == "lighting":
        return LightChange(kw.get("schedule", [(50, 1.5), (100, 0.6), (128, 1.0)]), kw.get("start", 0))
    if kind in ("loose_object", "roller", "abnormal_motion"):
        return Roller(kw.get("x0", 170), kw.get("x1", 470), kw.get("y", 314), kw.get("r", 30), kw.get("period", 64),
                      kw.get("start", 0), kw.get("stop_at"))
    if kind == "placard":
        return Placard(kw.get("lines"), kw.get("origin", (36, 196)), kw.get("start", 0), kw.get("stop_at"))
    raise ValueError(f"unknown effect '{kind}'")


EFFECT_KINDS = ("smoke", "fire", "leak", "person", "hot_work", "overheating", "lighting", "loose_object", "placard")
