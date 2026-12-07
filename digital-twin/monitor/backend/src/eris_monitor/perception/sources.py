"""Where frames come from: a synthetic scene, a video file, or a live camera (RTSP or USB).

Every source can be wrapped in a :class:`FaultInjector`, which lets the demo and the failure
tests cut the feed, freeze it or black it out without touching the source itself.
"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import cv2
import numpy as np


class FrameSource:
    kind = "rgb"          # rgb | thermal
    fps = 15.0
    live = True           # False for a file that ends
    label = "source"
    exhausted = False

    def open(self) -> None:
        pass

    def read(self) -> tuple[bool, np.ndarray | None]:
        raise NotImplementedError

    def reconnect(self) -> None:
        pass

    def close(self) -> None:
        pass

    def meta(self) -> dict[str, Any]:
        """What the source itself knows about the frame it returned last (real cameras: nothing)."""
        return {}


class SyntheticSource(FrameSource):
    label = "synthetic"

    def __init__(self, kind: str = "rgb", seed: int = 0, fps: float = 15.0, **scene_kw: Any) -> None:
        from ..sim.scenes import Scene

        self.kind, self.fps = kind, fps
        self.scene = Scene(kind=kind, seed=seed, **scene_kw)
        self._meta: dict[str, Any] = {}

    def read(self) -> tuple[bool, np.ndarray | None]:
        frame = self.scene.frame()
        h, w = frame.shape[:2]
        people = [[x / w, y / h, bw / w, bh / h] for x, y, bw, bh in self.scene.last_people]
        self._meta = {"sim_persons": people} if people else {}
        return True, frame

    def meta(self) -> dict[str, Any]:
        return self._meta


class FileSource(FrameSource):
    label = "file"

    def __init__(self, path: str | Path, loop: bool = True, kind: str = "rgb") -> None:
        self.path, self.loop, self.kind = Path(path), loop, kind
        self.live = loop
        self.cap: cv2.VideoCapture | None = None

    def open(self) -> None:
        self.cap = cv2.VideoCapture(str(self.path))
        if not self.cap.isOpened():
            raise OSError(f"cannot open video file {self.path}")
        fps = float(self.cap.get(cv2.CAP_PROP_FPS) or 0)
        self.fps = fps if 1.0 <= fps <= 120.0 else 15.0

    def read(self) -> tuple[bool, np.ndarray | None]:
        if self.cap is None:
            self.open()
        ok, frame = self.cap.read()
        if not ok and self.loop:
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, frame = self.cap.read()
        if not ok:
            self.exhausted = True
            return False, None
        return True, frame

    def close(self) -> None:
        if self.cap is not None:
            self.cap.release()
            self.cap = None


class StreamSource(FrameSource):
    """RTSP or HTTP stream, or a USB camera given by index."""

    label = "stream"

    def __init__(self, target: str | int, kind: str = "rgb", fps: float = 15.0) -> None:
        self.target, self.kind, self.fps = target, kind, fps
        self.cap: cv2.VideoCapture | None = None

    def open(self) -> None:
        self.cap = cv2.VideoCapture(self.target)
        self.cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)  # we want the newest frame, not a queue of old ones
        fps = float(self.cap.get(cv2.CAP_PROP_FPS) or 0)
        if 1.0 <= fps <= 120.0:
            self.fps = fps

    def read(self) -> tuple[bool, np.ndarray | None]:
        if self.cap is None or not self.cap.isOpened():
            return False, None
        ok, frame = self.cap.read()
        return (True, frame) if ok and frame is not None else (False, None)

    def reconnect(self) -> None:
        self.close()
        self.open()

    def close(self) -> None:
        if self.cap is not None:
            self.cap.release()
            self.cap = None


class FaultInjector(FrameSource):
    FAULTS = ("cut", "freeze", "dark")

    def __init__(self, inner: FrameSource) -> None:
        self.inner = inner
        self.kind, self.fps, self.live, self.label = inner.kind, inner.fps, inner.live, inner.label
        self.fault: str | None = None
        self._last: np.ndarray | None = None
        self._lock = threading.Lock()   # a read never runs on a source that another thread is swapping out or closing

    @property
    def exhausted(self) -> bool:  # type: ignore[override]
        return self.inner.exhausted

    @property
    def scene(self):
        return getattr(self.inner, "scene", None)

    def set(self, fault: str | None) -> None:
        if fault not in (None, *self.FAULTS):
            raise ValueError(f"unknown camera fault '{fault}'")
        self.fault = fault

    def open(self) -> None:
        self.inner.open()
        self.fps = self.inner.fps

    def read(self) -> tuple[bool, np.ndarray | None]:
        if self.fault == "cut":
            return False, None
        if self.fault == "freeze" and self._last is not None:
            return True, self._last
        with self._lock:
            ok, frame = self.inner.read()
        if ok and frame is not None:
            if self.fault == "dark":
                frame = (frame.astype(np.float32) * 0.03).astype(np.uint8)
            self._last = frame
        return ok, frame

    def meta(self) -> dict[str, Any]:
        return {} if self.fault else self.inner.meta()

    def reconnect(self) -> None:
        if self.fault != "cut":
            with self._lock:
                self.inner.reconnect()

    def swap(self, new: "FaultInjector") -> None:
        """Play another source on this camera: the new one is opened first, then switched in and the old one
        closed while no read is in progress."""
        new.inner.open()
        with self._lock:
            old, self.inner = self.inner, new.inner
            self.fps, self.live, self.label = new.inner.fps, new.inner.live, new.inner.label
            self.fault, self._last = None, None
            old.close()

    def close(self) -> None:
        with self._lock:
            self.inner.close()


def make_source(spec: dict[str, Any] | None, kind: str = "rgb", root: Path | None = None) -> FaultInjector:
    spec = dict(spec or {"type": "synthetic"})
    typ = spec.pop("type", "synthetic")
    spec.pop("title", None)      # a label for people (see footage.describe_source), not a source parameter
    if typ == "synthetic":
        if spec.get("background") and root is not None and not Path(spec["background"]).is_absolute():
            spec["background"] = str(root / spec["background"])
        inner: FrameSource = SyntheticSource(kind=kind, seed=int(spec.pop("seed", 0)), fps=float(spec.pop("fps", 15.0)), **spec)
    elif typ == "file":
        path = Path(spec["path"])
        # ``loop: false`` plays the clip once; the perception service then puts the camera's default source back.
        inner = FileSource(path if path.is_absolute() or root is None else root / path, loop=bool(spec.get("loop", True)), kind=kind)
    elif typ in ("rtsp", "http", "stream"):
        inner = StreamSource(spec["url"], kind=kind, fps=float(spec.get("fps", 15.0)))
    elif typ == "usb":
        inner = StreamSource(int(spec.get("index", 0)), kind=kind, fps=float(spec.get("fps", 15.0)))
    else:
        raise ValueError(f"unknown camera source type '{typ}'")
    return FaultInjector(inner)
