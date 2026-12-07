"""Rolling frame buffer: the last two minutes of every camera, as JPEG.

The evidence worker cuts the before-and-after clip for an alert out of this buffer, and the
console's live view reads the newest frame from it.

* :class:`MemoryFrameBuffer` keeps the frames in memory (single process, tests, replay).
* :class:`DiskFrameBuffer` keeps them as files in a shared directory, so the perception
  container can write and the evidence and API containers can read. On the vessel that
  directory should be a RAM disk so the flash storage is not worn out.
"""
from __future__ import annotations

import os
import threading
from collections import deque
from pathlib import Path


class FrameBuffer:
    def put(self, camera: str, ts: float, jpeg: bytes) -> None:
        raise NotImplementedError

    def window(self, camera: str, t0: float, t1: float) -> list[tuple[float, bytes]]:
        raise NotImplementedError

    def latest(self, camera: str) -> tuple[float, bytes] | None:
        raise NotImplementedError

    def nearest(self, camera: str, ts: float) -> tuple[float, bytes] | None:
        frames = self.window(camera, ts - 3.0, ts + 3.0)
        return min(frames, key=lambda f: abs(f[0] - ts)) if frames else self.latest(camera)

    def stats(self) -> dict[str, dict[str, float]]:
        return {}


class MemoryFrameBuffer(FrameBuffer):
    def __init__(self, seconds: float = 120.0) -> None:
        self.seconds = seconds
        self._frames: dict[str, deque] = {}
        self._lock = threading.Lock()

    def put(self, camera: str, ts: float, jpeg: bytes) -> None:
        with self._lock:
            q = self._frames.setdefault(camera, deque())
            q.append((ts, jpeg))
            while q and ts - q[0][0] > self.seconds:
                q.popleft()

    def window(self, camera: str, t0: float, t1: float) -> list[tuple[float, bytes]]:
        with self._lock:
            return [f for f in self._frames.get(camera, ()) if t0 <= f[0] <= t1]

    def latest(self, camera: str) -> tuple[float, bytes] | None:
        with self._lock:
            q = self._frames.get(camera)
            return q[-1] if q else None

    def stats(self) -> dict[str, dict[str, float]]:
        with self._lock:
            return {c: {"frames": len(q), "seconds": round(q[-1][0] - q[0][0], 1) if q else 0.0,
                        "bytes": sum(len(f[1]) for f in q)} for c, q in self._frames.items()}


class DiskFrameBuffer(FrameBuffer):
    def __init__(self, directory: Path, seconds: float = 120.0) -> None:
        self.dir, self.seconds = Path(directory), seconds
        self.dir.mkdir(parents=True, exist_ok=True)
        self._last_prune: dict[str, float] = {}

    def _cam(self, camera: str) -> Path:
        d = self.dir / "".join(c if c.isalnum() or c in "-_" else "_" for c in camera)
        d.mkdir(parents=True, exist_ok=True)
        return d

    def put(self, camera: str, ts: float, jpeg: bytes) -> None:
        d = self._cam(camera)
        tmp = d / f".{int(ts * 1000)}.tmp"
        tmp.write_bytes(jpeg)
        os.replace(tmp, d / f"{int(ts * 1000)}.jpg")
        if ts - self._last_prune.get(camera, 0.0) > 5.0:
            self._last_prune[camera] = ts
            cutoff = int((ts - self.seconds) * 1000)
            for f in d.glob("*.jpg"):
                try:
                    if int(f.stem) < cutoff:
                        f.unlink()
                except (ValueError, OSError):
                    pass

    def _index(self, camera: str) -> list[tuple[float, Path]]:
        out = []
        for f in self._cam(camera).glob("*.jpg"):
            try:
                out.append((int(f.stem) / 1000.0, f))
            except ValueError:
                pass
        return sorted(out)

    def window(self, camera: str, t0: float, t1: float) -> list[tuple[float, bytes]]:
        out = []
        for ts, f in self._index(camera):
            if t0 <= ts <= t1:
                try:
                    out.append((ts, f.read_bytes()))
                except OSError:
                    pass
        return out

    def latest(self, camera: str) -> tuple[float, bytes] | None:
        idx = self._index(camera)
        for ts, f in reversed(idx):
            try:
                return ts, f.read_bytes()
            except OSError:
                continue
        return None

    def stats(self) -> dict[str, dict[str, float]]:
        out = {}
        for d in self.dir.iterdir():
            if d.is_dir():
                idx = self._index(d.name)
                out[d.name] = {"frames": len(idx), "seconds": round(idx[-1][0] - idx[0][0], 1) if idx else 0.0}
        return out


def make_buffer(settings) -> FrameBuffer:
    if settings.frame_buffer == "disk":
        return DiskFrameBuffer(settings.buffer_dir, settings.buffer_seconds)
    return MemoryFrameBuffer(settings.buffer_seconds)
