"""Recorded footage: the catalogue of clips, and what a camera's picture really is.

Nothing on the control-room screen may pass a recording or a drawn scene off as this boat, now. Every camera
source is therefore described as one of three kinds:

* ``live``       a real camera stream (RTSP, HTTP or USB);
* ``recording``  a video file, with the title the footage catalogue gives it (else its file name);
* ``simulated``  the drawn (synthetic) scene, or the engine model behind the telemetry.

The same description is stored on every alert at the moment it is raised (``meta.source``).
"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

LIVE = {"kind": "live", "title": None}
SIMULATED_ENGINE = {"kind": "simulated", "title": "Simulated engine model"}
DRAWN_SCENE = "Computer-drawn scene"
DRAWN_THERMAL = "Simulated thermal image"


class FootageCatalogue:
    """``data/video/catalog.json``: the clips that may be played on a camera. Read again when the file changes."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.path = self.root / "data" / "video" / "catalog.json"
        self._lock = threading.Lock()
        self._mtime: float | None = None
        self._clips: list[dict[str, Any]] = []
        self._titles: dict[str, str] = {}

    def _load(self) -> None:
        try:
            mtime = self.path.stat().st_mtime
        except OSError:
            mtime = None
        with self._lock:
            if mtime == self._mtime:
                return
            clips: list[dict[str, Any]] = []
            if mtime is not None:
                try:
                    clips = list(json.loads(self.path.read_text(encoding="utf-8")).get("clips") or [])
                except (OSError, ValueError, AttributeError):
                    clips = []
            self._clips = clips
            self._titles = {_norm(c["path"]): str(c["title"]) for c in clips if c.get("path") and c.get("title")}
            self._mtime = mtime

    def clips(self) -> list[dict[str, Any]]:
        """The clips whose file is present on this machine."""
        self._load()
        return [c for c in self._clips if c.get("path") and (self.root / c["path"]).exists()]

    def paths(self) -> set[str]:
        return {c["path"] for c in self.clips()}

    def title(self, path: str | Path | None) -> str | None:
        """The catalogue's title for a clip, or None when the catalogue does not list it."""
        if not path:
            return None
        self._load()
        p = Path(path)
        if p.is_absolute():
            try:
                p = p.relative_to(self.root)
            except ValueError:
                pass
        return self._titles.get(_norm(p))


def _norm(path: str | Path) -> str:
    return str(path).replace("\\", "/").lstrip("./")


def describe_source(spec: dict[str, Any] | None, camera_kind: str = "rgb",
                    catalogue: FootageCatalogue | None = None) -> dict[str, Any]:
    """``{"kind": "live" | "recording" | "simulated", "title": str | None}`` for a camera source spec."""
    spec = spec or {"type": "synthetic"}
    typ = spec.get("type", "synthetic")
    if typ == "file":
        path = spec.get("path")
        title = spec.get("title") or (catalogue.title(path) if catalogue is not None else None) \
            or (Path(str(path)).name if path else None)
        return {"kind": "recording", "title": title}
    if typ == "synthetic":
        return {"kind": "simulated", "title": spec.get("title") or (DRAWN_THERMAL if camera_kind == "thermal" else DRAWN_SCENE)}
    return {"kind": "live", "title": spec.get("title")}
