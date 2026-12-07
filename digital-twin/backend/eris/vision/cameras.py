"""The camera list. One YAML file so a new camera is a config change, not a code change."""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml

MEDIA = Path(os.environ.get("MEDIA_DIR", Path(__file__).resolve().parents[3] / "media"))


@dataclass(frozen=True)
class Camera:
    id: str
    name: str
    space: str                       # the compartment it watches, e.g. "Main engine room"
    src: str                         # file under media/, or an rtsp:// URL later
    crop: tuple[float, float, float, float] = (0, 0, 1, 1)  # part of the source frame this camera is
    mirror: bool = False
    stand_in: bool = False           # footage borrowed from another ship or reused, shown as such
    credit: str | None = None
    track: str | None = None         # detection track JSON under media/tracks/
    poster: str | None = None
    extra: dict = field(default_factory=dict)

    def public(self) -> dict:
        d = asdict(self)
        d["url"] = None if self.src.startswith(("rtsp://", "http")) else f"/media/{self.src}"
        d["poster_url"] = f"/media/{self.poster}" if self.poster else None
        d["track_url"] = f"/media/tracks/{self.track}" if self.track and (MEDIA / "tracks" / self.track).exists() else None
        return d


def load(path: Path | None = None) -> list[Camera]:
    path = path or MEDIA / "cameras.yaml"
    if not path.exists():
        return []
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    cams = []
    for c in raw.get("cameras", []):
        known = {k: c[k] for k in Camera.__dataclass_fields__ if k in c and k != "extra"}
        if "crop" in known:
            known["crop"] = tuple(float(v) for v in known["crop"])
        cams.append(Camera(**known, extra={k: v for k, v in c.items() if k not in Camera.__dataclass_fields__}))
    return cams


def by_id(cam_id: str) -> Camera | None:
    return next((c for c in load() if c.id == cam_id), None)
