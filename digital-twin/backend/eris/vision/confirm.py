"""Turn noisy per-frame detections into confirmed ones.

A class is confirmed on a camera when it appears in at least `k` of the last `n` frames
with confidence >= `min_conf`. After a confirmation the same class on the same camera is
quiet for `cooldown_s`, so one fire opens one alarm, not one per frame.
"""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field


@dataclass
class Box:
    cls: str
    conf: float
    box: tuple[float, float, float, float]  # x, y, w, h as fractions of the frame


@dataclass
class Confirmed:
    camera: str
    cls: str
    t: float                 # time of the confirming frame (video seconds or epoch seconds)
    first_t: float           # first frame of the k that confirmed it
    conf: float              # best confidence among those frames
    box: tuple[float, float, float, float]


@dataclass
class Confirmer:
    k: int = 3
    n: int = 5
    min_conf: float = 0.45
    cooldown_s: float = 60.0
    _win: dict = field(default_factory=lambda: defaultdict(lambda: deque()))
    _last: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not 1 <= self.k <= self.n:
            raise ValueError("need 1 <= k <= n")

    def feed(self, camera: str, t: float, boxes: list[Box], classes: tuple[str, ...]) -> list[Confirmed]:
        """Feed one frame. Returns the detections this frame confirms (usually none)."""
        out: list[Confirmed] = []
        for cls in classes:
            hits = [b for b in boxes if b.cls == cls and b.conf >= self.min_conf]
            win = self._win[(camera, cls)]
            best = max(hits, key=lambda b: b.conf) if hits else None
            win.append((t, best))
            while len(win) > self.n:
                win.popleft()
            frames = [(ft, b) for ft, b in win if b is not None]
            if len(frames) < self.k:
                continue
            last = self._last.get((camera, cls))
            if last is not None and t - last < self.cooldown_s:
                continue
            self._last[(camera, cls)] = t
            top = max((b for _, b in frames), key=lambda b: b.conf)
            out.append(Confirmed(camera, cls, t, frames[0][0], top.conf, top.box))
        return out

    def reset(self, camera: str | None = None) -> None:
        for key in [k for k in self._last if camera is None or k[0] == camera]:
            del self._last[key]
        for key in [k for k in self._win if camera is None or k[0] == camera]:
            del self._win[key]
