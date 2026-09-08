"""Deterministic synthetic engine-room benchmark generator (numpy + OpenCV only).

Renders labeled 640x360 @ 15 fps mp4 clips into ./clips and writes ./labels.json,
then re-opens every clip to verify frame counts and writes ./preview.png.

    python generate.py                # generate clips + labels + preview
    python generate.py --copy-demos   # also copy 5 demo clips into backend/sample_videos (new files only)
"""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

import cv2
import numpy as np

W, H, FPS = 640, 360, 15
FLOOR_Y = int(H * 0.60)  # floor = bottom 40% of the frame
ROOT = Path(__file__).resolve().parent
CLIP_DIR = ROOT / "clips"
SAMPLE_DIR = ROOT.parent.parent / "yacht-monitoring-prototype" / "backend" / "sample_videos"

_yy, _xx = np.mgrid[0:H, 0:W].astype(np.float32)
VIGNETTE = (1.0 - 0.22 * (((_xx - W / 2) / (W / 2)) ** 2 + ((_yy - H / 2) / (H / 2)) ** 2))[..., None]


# --------------------------------------------------------------------------- background
def _pipe_h(img, y, r, color, x0=0, x1=W):
    c = np.array(color, np.float32)
    for dy in range(-r, r + 1):
        k = 0.45 + 0.55 * np.cos(dy / (r + 1) * np.pi / 2) ** 1.5
        if -0.6 * r < dy < -0.2 * r:
            k *= 1.3  # specular band
        img[y + dy, x0:x1] = c * k


def _pipe_v(img, x, r, color, y0=0, y1=H):
    c = np.array(color, np.float32)
    for dx in range(-r, r + 1):
        k = 0.45 + 0.55 * np.cos(dx / (r + 1) * np.pi / 2) ** 1.5
        if -0.6 * r < dx < -0.2 * r:
            k *= 1.3
        img[y0:y1, x + dx] = c * k


def engine_box(dx):
    return 215 + dx, 445 + dx, 118, 262  # x0, x1, y0 (top of block), y1 (bottom)


def build_background(rng, dx=0, tone=0.0, orange_part=False):
    img = np.zeros((H, W, 3), np.float32)
    steel = np.array([1.07, 1.03, 1.0], np.float32)  # BGR: slightly bluish steel
    y = np.arange(H, dtype=np.float32)
    wall = 50 + tone + 14 * (1 - y[:FLOOR_Y] / FLOOR_Y)
    img[:FLOOR_Y] = wall[:, None, None] * steel
    img[:FLOOR_Y] += cv2.GaussianBlur(rng.normal(0, 4, (FLOOR_Y, W)).astype(np.float32), (0, 0), 2)[..., None]
    # wall panels, seams, rivets
    for x in range(40, W, 80):
        cv2.line(img, (x, 0), (x, FLOOR_Y), (34, 35, 36), 2)
        cv2.line(img, (x + 2, 0), (x + 2, FLOOR_Y), (72, 74, 76), 1)
        for yv in (100, 190):
            for xr in (x + 8, x + 72):
                cv2.circle(img, (xr, yv), 2, (78, 80, 82), -1)
    cv2.line(img, (0, 95), (W, 95), (36, 37, 38), 2)
    cv2.line(img, (0, 97), (W, 97), (70, 72, 74), 1)
    # ceiling light fixtures
    for lx in (110, 470):
        cv2.rectangle(img, (lx - 45, 2), (lx + 45, 9), (205, 210, 212), -1)
        glow = np.exp(-(((_xx - lx) / 140) ** 2 + ((_yy - 5) / 70) ** 2))
        img += (glow * 22)[..., None]
    # pipes: grey, muted green (sea water), vertical riser with flanges
    _pipe_h(img, 30, 11, (82, 86, 90))
    _pipe_h(img, 62, 7, (66, 92, 70))
    for fx in range(60, W, 150):
        cv2.rectangle(img, (fx, 17), (fx + 8, 43), (60, 62, 64), -1)
    _pipe_v(img, 585, 9, (78, 82, 86), 0, FLOOR_Y + 30)
    cv2.rectangle(img, (572, 150), (598, 158), (58, 60, 62), -1)
    # floor with perspective plates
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
    img[FLOOR_Y:FLOOR_Y + 5] *= 0.6  # wall/floor junction shadow
    # engine block
    x0, x1, y0, y1 = engine_box(dx)
    cv2.rectangle(img, (x0 - 25, y1 - 6), (x1 + 25, y1 + 8), (36, 38, 40), -1)  # skid
    grad = np.linspace(1.18, 0.78, x1 - x0, dtype=np.float32)
    img[y0:y1, x0:x1] = np.array([70, 72, 74], np.float32) * grad[None, :, None]
    for yr in range(y0 + 30, y1 - 10, 22):
        cv2.line(img, (x0 + 4, yr), (x1 - 4, yr), (50, 52, 54), 2)
    cv2.rectangle(img, (x0 + 10, y0 - 22), (x1 - 10, y0), (58, 60, 63), -1)
    for i in range(6):
        cx = x0 + 24 + i * (x1 - x0 - 48) // 5
        cv2.rectangle(img, (cx - 13, y0 - 34), (cx + 13, y0 - 22), (84, 86, 89), -1)
        cv2.circle(img, (cx, y0 - 28), 3, (40, 40, 42), -1)
    cv2.rectangle(img, (x0 + 15, y0 + 6), (x1 - 42, y0 + 18), (64, 70, 78), -1)  # exhaust manifold
    cv2.circle(img, (x1 - 25, y0 + 12), 16, (74, 79, 86), -1)  # turbo
    cv2.circle(img, (x1 - 25, y0 + 12), 9, (48, 50, 54), 2)
    cv2.circle(img, (x0 - 5, 200), 46, (55, 58, 60), -1)  # flywheel housing
    cv2.circle(img, (x0 - 5, 200), 46, (38, 40, 42), 3)
    cv2.circle(img, (x0 - 5, 200), 14, (76, 79, 82), -1)
    if orange_part:  # static orange-painted pump + handwheel (fire hard negative)
        org = np.array([28, 118, 232], np.float32)
        cv2.rectangle(img, (478, 232), (552, 300), (40, 42, 44), -1)  # pedestal
        cv2.rectangle(img, (552, 246), (612, 288), (92, 84, 70), -1)  # motor (blue-grey)
        cv2.circle(img, (512, 250), 34, tuple(float(v) for v in org * 0.95), -1)  # volute
        cv2.rectangle(img, (486, 252), (548, 296), tuple(float(v) for v in org), -1)
        cv2.circle(img, (512, 250), 34, tuple(float(v) for v in org * 0.6), 3)
        cv2.circle(img, (500, 238), 10, tuple(float(v) for v in np.minimum(org * 1.25, 255)), -1)  # paint sheen
        cv2.circle(img, (512, 196), 17, tuple(float(v) for v in org * 0.85), 4)  # valve handwheel
        cv2.line(img, (512, 214), (512, 222), (60, 62, 64), 4)
    return img * VIGNETTE


def finalize(img, rng, t, flicker=0.02, noise=1.5, gain=1.0):
    f = gain * (1.0 + flicker * (0.6 * np.sin(2 * np.pi * t / 23.0) + 0.4 * rng.uniform(-1, 1)))
    out = img * f + rng.normal(0, noise, (H, W, 1)).astype(np.float32)
    return np.clip(out, 0, 255).astype(np.uint8)


# --------------------------------------------------------------------------- effects
class Smoke:
    def __init__(self, rng, src, start, drift):
        self.rng, self.src, self.start, self.drift = rng, src, start, drift
        self.puffs = []
        t = rng.random((H // 2, W // 4)).astype(np.float32)
        t = cv2.GaussianBlur(t, (0, 0), 3)
        self.tex = 0.55 + (t - t.min()) / (t.max() - t.min() + 1e-6) * 0.75

    def apply(self, img, t):
        if t < self.start:
            return img
        rng, k = self.rng, t - self.start
        for _ in range(1 + (k > 15) + (k > 45)):
            self.puffs.append([self.src[0] + rng.normal(0, 3), self.src[1] + rng.normal(0, 2),
                               rng.uniform(5, 9) + min(k, 60) * 0.08, self.drift + rng.normal(0, 0.25),
                               -rng.uniform(1.0, 1.8), rng.uniform(0.25, 0.4)])
        acc = np.zeros((H // 4, W // 4), np.float32)
        gy, gx = np.mgrid[0:H // 4, 0:W // 4].astype(np.float32)
        alive = []
        for p in self.puffs:
            p[0] += p[3] + rng.normal(0, 0.3)
            p[1] += p[4]
            p[2] += 0.35
            p[5] *= 0.986
            if p[1] + p[2] < -10 or p[5] < 0.03:
                continue
            alive.append(p)
            s = p[2] / 4
            acc += p[5] * np.exp(-((gx - p[0] / 4) ** 2 + (gy - p[1] / 4) ** 2) / (2 * s * s))
        self.puffs = alive
        off = int(t * 0.6) % (H // 4)
        tex = self.tex[off:off + H // 4]
        a = (1 - np.exp(-1.4 * acc)) * tex
        a = cv2.resize(a, (W, H), interpolation=cv2.INTER_LINEAR)
        a = np.clip(cv2.GaussianBlur(a, (0, 0), 2) * 0.75, 0, 0.8)[..., None]
        col = np.array([200, 202, 206], np.float32)
        return img * (1 - a) + col * a


class Fire:
    def __init__(self, rng, base, start, size):
        self.rng, self.base, self.start, self.size = rng, base, start, size

    def _tongue(self, cx, by, th, tw):
        rng, s = self.rng, np.linspace(0, 1, 14)
        hw = np.where(s < 0.25, 0.7 + 1.2 * s, (1 - s) / 0.75) * tw / 2
        sway = rng.normal(0, tw * 0.25) * s ** 1.5
        jit = rng.normal(0, tw * 0.05, s.size)
        ys = by - s * th
        left = np.stack([cx - hw + sway + jit, ys], 1)
        right = np.stack([cx + hw + sway - jit, ys], 1)[::-1]
        return np.concatenate([left, right]).astype(np.int32)

    def apply(self, img, t):
        if t < self.start:
            return img
        rng, (bx, by) = self.rng, self.base
        grow = min(1.0, 0.25 + (t - self.start) / 20)
        flick = rng.uniform(0.6, 1.25)
        h, w = self.size * grow * flick, self.size * 0.6 * grow * rng.uniform(0.8, 1.2)
        mask = np.zeros((H, W), np.uint8)
        for _ in range(int(rng.integers(3, 6))):
            mask = cv2.fillPoly(mask, [self._tongue(bx + rng.normal(0, w * 0.22), by, h * rng.uniform(0.5, 1.0),
                                                    w * rng.uniform(0.4, 0.75))], 255, cv2.LINE_AA)
        e1 = max(3, int(w * 0.12)) | 1
        e2 = max(5, int(w * 0.3)) | 1
        m0 = cv2.GaussianBlur(mask, (0, 0), 2.5).astype(np.float32)[..., None] / 255
        m1 = cv2.GaussianBlur(cv2.erode(mask, np.ones((e1, e1), np.uint8)), (0, 0), 3).astype(np.float32)[..., None] / 255
        m2 = cv2.GaussianBlur(cv2.erode(mask, np.ones((e2, e2), np.uint8)), (0, 0), 4).astype(np.float32)[..., None] / 255
        # flickering light cast on surroundings
        glow = np.exp(-(((_xx - bx) / (1.6 * h + 1)) ** 2 + ((_yy - (by - h / 2)) / (1.3 * h + 1)) ** 2))
        img = img + (glow * 45 * flick)[..., None] * np.array([0.15, 0.5, 1.0], np.float32)
        inten = rng.uniform(0.85, 1.0)
        for m, col in ((m0, (20, 70, 235)), (m1, (35, 155, 255)), (m2, (175, 240, 255))):
            a = np.clip(m * inten, 0, 1)
            img = img * (1 - a) + np.array(col, np.float32) * a
        return img


class Leak:
    def __init__(self, rng, center, start, rmax, n):
        self.c, self.start, self.rmax, self.n = center, start, rmax, n
        self.amp = rng.uniform(0.05, 0.18, 5)
        self.ph = rng.uniform(0, 2 * np.pi, 5)

    def apply(self, img, t):
        if t < self.start:
            return img
        k = (t - self.start) / max(1, self.n - 1 - self.start)
        r0 = 4 + (self.rmax - 4) * k ** 0.75
        th = np.linspace(0, 2 * np.pi, 90, endpoint=False)
        r = r0 * (1 + sum(a * np.sin((i + 2) * th + p) for i, (a, p) in enumerate(zip(self.amp, self.ph))))
        cx, cy = self.c
        pts = np.stack([cx + r * np.cos(th), cy + 0.42 * r * np.sin(th)], 1).astype(np.int32)
        mask = cv2.fillPoly(np.zeros((H, W), np.uint8), [pts], 255, cv2.LINE_AA)
        m = cv2.GaussianBlur(mask, (0, 0), 1.5).astype(np.float32)[..., None] / 255
        img = img * (1 - 0.78 * m) + np.array([14, 17, 21], np.float32) * 0.78 * m
        # glossy reflections of the ceiling lights (inside the puddle only)
        hl = np.zeros((H, W), np.float32)
        cv2.ellipse(hl, (int(cx - 0.3 * r0), int(cy - 0.1 * r0)), (max(1, int(0.32 * r0)), max(1, int(0.05 * r0))),
                    -8, 0, 360, 1.0, -1)
        cv2.ellipse(hl, (int(cx + 0.35 * r0), int(cy + 0.05 * r0)), (max(1, int(0.15 * r0)), max(1, int(0.03 * r0))),
                    -8, 0, 360, 0.6, -1)
        hl = cv2.GaussianBlur(hl, (0, 0), 2)[..., None] * m
        return img + hl * 60


def draw_person(mask, cx, foot_y, hp, phase, direction):
    top = foot_y - hp
    hr = int(0.075 * hp)
    head = (int(cx + direction * 0.02 * hp), int(top + hr))
    sh_y, hip_y = top + 0.19 * hp, top + 0.53 * hp
    sw, hw = 0.12 * hp, 0.085 * hp
    cv2.circle(mask, head, hr, 255, -1, cv2.LINE_AA)
    cv2.line(mask, head, (int(cx), int(sh_y)), 255, max(2, int(0.06 * hp)), cv2.LINE_AA)
    torso = np.array([[cx - sw, sh_y], [cx + sw, sh_y], [cx + hw, hip_y], [cx - hw, hip_y]], np.int32)
    cv2.fillPoly(mask, [torso], 255, cv2.LINE_AA)
    swing = 0.45 * np.sin(phase)
    leg = foot_y - hip_y
    lt, at = max(3, int(0.075 * hp)), max(2, int(0.05 * hp))
    for sgn in (1, -1):
        a = sgn * swing
        knee = (cx + 0.5 * leg * np.sin(a), hip_y + 0.5 * leg * np.cos(a))
        b = a - direction * max(0.0, -sgn * np.sin(phase)) * 0.5
        foot = (knee[0] + 0.5 * leg * np.sin(b), knee[1] + 0.5 * leg * np.cos(b))
        hip = (int(cx + sgn * 0.03 * hp), int(hip_y))
        cv2.line(mask, hip, (int(knee[0]), int(knee[1])), 255, lt, cv2.LINE_AA)
        cv2.line(mask, (int(knee[0]), int(knee[1])), (int(foot[0]), int(foot[1])), 255, int(lt * 0.85), cv2.LINE_AA)
        cv2.line(mask, (int(foot[0]), int(foot[1])), (int(foot[0] + direction * 0.07 * hp), int(foot[1])), 255,
                 max(2, int(lt * 0.6)), cv2.LINE_AA)
        sh = (cx + sgn * sw * 0.85, sh_y + 4)
        aa = -a * 0.8
        elbow = (sh[0] + 0.18 * hp * np.sin(aa), sh[1] + 0.18 * hp * np.cos(aa))
        hand = (elbow[0] + 0.17 * hp * np.sin(aa + direction * 0.25), elbow[1] + 0.17 * hp * np.cos(aa + direction * 0.25))
        cv2.line(mask, (int(sh[0]), int(sh[1])), (int(elbow[0]), int(elbow[1])), 255, at, cv2.LINE_AA)
        cv2.line(mask, (int(elbow[0]), int(elbow[1])), (int(hand[0]), int(hand[1])), 255, at, cv2.LINE_AA)


class Intruder:
    def __init__(self, start, x_start, speed, hp, foot_y):
        self.start, self.x0, self.v, self.hp, self.fy = start, x_start, speed, hp, foot_y
        self.dir = 1 if speed > 0 else -1
        self.visible = []

    def apply(self, img, t):
        if t < self.start:
            self.visible.append(False)
            return img
        k = t - self.start
        cx = self.x0 + self.v * k
        mask = np.zeros((H, W), np.uint8)
        draw_person(mask, cx, self.fy, self.hp, k * abs(self.v) / (0.55 * self.hp) * np.pi, self.dir)
        self.visible.append(int(mask.sum()) // 255 > 150)
        shadow = np.exp(-(((_xx - cx) / (0.22 * self.hp)) ** 2 + ((_yy - self.fy) / 6) ** 2))[..., None]
        img = img * (1 - 0.35 * shadow)
        a = mask.astype(np.float32)[..., None] / 255 * 0.95
        return img * (1 - a) + np.array([26, 26, 30], np.float32) * a


# --------------------------------------------------------------------------- thermal
def thermal_background(rng):
    g = np.full((H, W), 34, np.float32) + 6 * (_yy / H)
    x0, x1, y0, y1 = engine_box(0)
    g[FLOOR_Y:] = 30
    cv2.rectangle(g, (x0, y0), (x1, y1), 84, -1)
    cv2.rectangle(g, (x0 + 10, y0 - 22), (x1 - 10, y0), 92, -1)
    for i in range(6):
        cx = x0 + 24 + i * (x1 - x0 - 48) // 5
        cv2.rectangle(g, (cx - 13, y0 - 34), (cx + 13, y0 - 22), 100, -1)
    cv2.rectangle(g, (x0 + 15, y0 + 6), (x1 - 42, y0 + 18), 118, -1)  # exhaust manifold (warm, normal)
    cv2.circle(g, (x1 - 25, y0 + 12), 16, 112, -1)
    cv2.circle(g, (x0 - 5, 200), 46, 70, -1)
    cv2.rectangle(g, (0, 22), (W, 40), 52, -1)  # cool pipes
    cv2.rectangle(g, (0, 56), (W, 68), 46, -1)
    cv2.rectangle(g, (577, 0), (593, FLOOR_Y + 30), 58, -1)
    g += cv2.GaussianBlur(rng.normal(0, 3, (H, W)).astype(np.float32), (0, 0), 3)
    return cv2.GaussianBlur(g, (0, 0), 2.2)


def render_thermal(n, rng, start, spot=None, sig_max=15.0, flat=1.0):
    bg = thermal_background(rng)
    x0, x1, y0, y1 = engine_box(0)
    hx, hy = spot or (x1 - 70, y0 + 40)
    for t in range(n):
        g = bg.copy()
        if t >= start:
            k = (t - start) / max(1, n - 1 - start)
            k = k * k * (3 - 2 * k)
            peak, sig = 110 + 145 * k, 3 + sig_max * k
            blob = np.minimum(1.0, flat * np.exp(-((_xx - hx) ** 2 + (_yy - hy) ** 2) / (2 * sig * sig)))
            g = g + (peak - g) * blob
        g = g + rng.normal(0, 1.2, (H, W)).astype(np.float32) + 0.8 * np.sin(t / 11.0)
        yield cv2.cvtColor(np.clip(g, 0, 255).astype(np.uint8), cv2.COLOR_GRAY2BGR)


# --------------------------------------------------------------------------- clip specs
def ev(event_type, start, end, optional=False):
    return {"event_type": event_type, "start_frame": int(start), "end_frame": int(end), "optional": bool(optional)}


SPECS = [
    dict(name="normal_1", n=150, seed=101, scenario="normal"),
    dict(name="normal_2", n=135, seed=102, scenario="normal", dx=-30, tone=6, flicker=0.035),
    dict(name="smoke_1", n=165, seed=201, scenario="smoke", src=(420, 120), start=30, drift=0.5),
    dict(name="smoke_2", n=150, seed=202, scenario="smoke", src=(520, 262), start=45, drift=-0.6, dx=-25),
    dict(name="fire_1", n=150, seed=301, scenario="fire", base=(150, 300), start=30, size=80),
    dict(name="fire_2", n=135, seed=302, scenario="fire", base=(395, 116), start=40, size=60, dx=-20),
    dict(name="leak_1", n=180, seed=401, scenario="leak", center=(470, 312), start=20, rmax=85),
    dict(name="leak_2", n=165, seed=402, scenario="leak", center=(150, 322), start=30, rmax=70, dx=20),
    dict(name="intruder_1", n=165, seed=501, scenario="intruder", start=10, x_start=-40, speed=5.0, hp=135, foot_y=338),
    dict(name="intruder_2", n=180, seed=502, scenario="intruder", start=12, x_start=W + 35, speed=-4.4, hp=118,
         foot_y=312, dx=-30),
    dict(name="thermal_overheat_1", n=165, seed=601, scenario="thermal", start=30),  # small spot (core ~0.15% of frame)
    dict(name="thermal_overheat_2", n=165, seed=602, scenario="thermal", start=25, spot=(290, 132), sig_max=31,
         flat=1.3),  # large spot with a saturated core (~1.3% of frame at the end)
    dict(name="hardneg_lighting", n=150, seed=701, scenario="lighting"),
    dict(name="hardneg_orange_static", n=135, seed=702, scenario="orange"),
]

DEMOS = {
    "smoke_1": "synthetic_engine_room_smoke.mp4",
    "fire_1": "synthetic_engine_room_fire.mp4",
    "leak_1": "synthetic_bilge_leak.mp4",
    "intruder_1": "synthetic_engine_room_intruder.mp4",
    "thermal_overheat_1": "synthetic_engine_thermal_overheat.mp4",
}


def render_clip(spec):
    rng = np.random.default_rng(spec["seed"])
    n, sc = spec["n"], spec["scenario"]
    if sc == "thermal":
        return (render_thermal(n, rng, spec["start"], spec.get("spot"), spec.get("sig_max", 15.0), spec.get("flat", 1.0)),
                [ev("overheating", spec["start"], n - 1)], "thermal", None)
    bg = build_background(rng, dx=spec.get("dx", 0), tone=spec.get("tone", 0.0), orange_part=(sc == "orange"))
    flick = spec.get("flicker", 0.02)
    effect, events = None, []
    if sc == "smoke":
        effect = Smoke(rng, spec["src"], spec["start"], spec["drift"])
        events = [ev("smoke", spec["start"], n - 1), ev("abnormal_motion", spec["start"], n - 1, optional=True)]
    elif sc == "fire":
        effect = Fire(rng, spec["base"], spec["start"], spec["size"])
        events = [ev("fire", spec["start"], n - 1), ev("abnormal_motion", spec["start"], n - 1, optional=True)]
    elif sc == "leak":
        effect = Leak(rng, spec["center"], spec["start"], spec["rmax"], n)
        events = [ev("leak", spec["start"], n - 1)]
    elif sc == "intruder":
        effect = Intruder(spec["start"], spec["x_start"], spec["speed"], spec["hp"], spec["foot_y"])

    def gen():
        for t in range(n):
            img = bg.copy()
            if effect is not None:
                img = effect.apply(img, t)
            gain = 1.0
            if sc == "lighting":  # sudden global light switching, nothing else changes
                gain = 1.0 if t < 50 else 1.5 if t < 100 else 0.6 if t < 128 else 1.0
            yield finalize(img, rng, t, flicker=flick, gain=gain)

    return gen(), events, "rgb", effect


def write_clip(spec):
    frames, events, kind, effect = render_clip(spec)
    path = CLIP_DIR / f"{spec['name']}.mp4"
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), FPS, (W, H))
    if not vw.isOpened():
        raise RuntimeError(f"cannot open VideoWriter for {path}")
    count = 0
    for fr in frames:
        vw.write(fr)
        count += 1
    vw.release()
    if spec["scenario"] == "intruder":
        vis = [i for i, v in enumerate(effect.visible) if v]
        events = [ev("abnormal_motion", vis[0], vis[-1]), ev("person", vis[0], vis[-1], optional=True)]
    return {"file": f"clips/{spec['name']}.mp4", "kind": kind, "n_frames": count,
            "duration_s": round(count / FPS, 2), "scenario": spec["scenario"], "seed": spec["seed"],
            "events": events}


def verify_and_preview(clips):
    thumbs, ok = [], True
    tw, th = 240, 135
    for c in clips:
        cap = cv2.VideoCapture(str(ROOT / c["file"]))
        frames, picks = 0, {int(c["n_frames"] * f) for f in (0.1, 0.4, 0.7, 0.97)}
        row = []
        while True:
            r, fr = cap.read()
            if not r:
                break
            if frames in picks:
                im = cv2.resize(fr, (tw, th), interpolation=cv2.INTER_AREA)
                cv2.putText(im, f"{c['file'][6:-4]} f{frames}", (4, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 255, 255),
                            1, cv2.LINE_AA)
                row.append(im)
            frames += 1
        cap.release()
        size = (ROOT / c["file"]).stat().st_size
        good = frames == c["n_frames"] and size < 2_000_000
        ok &= good
        print(f"{c['file']:32s} frames={frames:4d} expected={c['n_frames']:4d} size={size / 1e6:.2f}MB "
              f"{'OK' if good else 'MISMATCH'} events={[(e['event_type'], e['start_frame'], e['end_frame']) for e in c['events']]}")
        while len(row) < 4:
            row.append(np.zeros((th, tw, 3), np.uint8))
        thumbs.append(np.hstack(row))
    cv2.imwrite(str(ROOT / "preview.png"), np.vstack(thumbs))
    return ok


def copy_demos():
    SAMPLE_DIR.mkdir(parents=True, exist_ok=True)
    for src, dst in DEMOS.items():
        d = SAMPLE_DIR / dst
        if d.exists():
            print(f"skip (exists, not overwriting): {d}")
            continue
        shutil.copyfile(CLIP_DIR / f"{src}.mp4", d)
        print(f"copied {src}.mp4 -> {d}")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--copy-demos", action="store_true", help="copy 5 demo clips into backend/sample_videos")
    ap.add_argument("--only", nargs="*", help="only (re)render these clip names (labels.json still lists all)")
    args = ap.parse_args()
    CLIP_DIR.mkdir(parents=True, exist_ok=True)
    old = {}
    if args.only and (ROOT / "labels.json").exists():
        old = {c["file"]: c for c in json.loads((ROOT / "labels.json").read_text())["clips"]}
    clips = []
    for spec in SPECS:
        f = f"clips/{spec['name']}.mp4"
        if args.only and spec["name"] not in args.only and f in old:
            clips.append(old[f])  # keep the previously rendered clip and its labels
        else:
            clips.append(write_clip(spec))
    labels = {"fps": FPS, "width": W, "height": H, "floor_y": FLOOR_Y,
              "note": "Synthetic, procedurally rendered by generate.py (deterministic seeds). end_frame is inclusive. "
                      "Optional events are not counted as misses if undetected.",
              "clips": clips}
    (ROOT / "labels.json").write_text(json.dumps(labels, indent=2))
    ok = verify_and_preview(clips)
    print("ALL OK" if ok else "SOME CLIPS FAILED VERIFICATION")
    if args.copy_demos:
        copy_demos()


if __name__ == "__main__":
    main()
