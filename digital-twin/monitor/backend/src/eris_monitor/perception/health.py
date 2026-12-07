"""Camera health: is this camera still showing us the space?

Three faults are watched, because each one silently blinds the system:

* ``camera_loss``    no frame has arrived for a few seconds (cable, power, network, crash);
* ``camera_frozen``  frames arrive but the picture is bit-for-bit identical for a long time
                     (a stuck encoder repeats its last frame; a real sensor always has noise);
* ``camera_dark``    the picture is almost black and flat (lens covered, lights out).

A fault becomes an event with origin ``camera_health`` and goes down the same alarm path as
a hazard. It closes when the picture is back.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np

NOTES = {"camera_loss": "No frame received for {s:.0f} s.",
         "camera_frozen": "The picture has not changed at all for {s:.0f} s.",
         "camera_dark": "The picture has been almost black for {s:.0f} s."}


@dataclass
class HealthConfig:
    loss_after_s: float = 5.0
    frozen_after_s: float = 8.0
    dark_after_s: float = 5.0
    dark_luma: float = 14.0
    dark_std: float = 7.0
    recover_s: float = 1.0      # a fault ends after this long of normal picture
    cooldown_s: float = 60.0


class CameraHealth:
    def __init__(self, camera: str, config: HealthConfig | None = None) -> None:
        self.camera, self.cfg = camera, config or HealthConfig()
        self.last_frame_ts: float | None = None
        self.started_ts: float | None = None
        self._thumb: np.ndarray | None = None
        self._same_since: float | None = None
        self._dark_since: float | None = None
        self._ok_since: dict[str, float | None] = {}
        self.open: dict[str, dict[str, Any]] = {}      # hazard -> {"start_ts", "event_id"}
        self._last_alert: dict[str, tuple[float, str]] = {}

    @property
    def state(self) -> str:
        for hazard, label in (("camera_loss", "lost"), ("camera_dark", "dark"), ("camera_frozen", "frozen")):
            if hazard in self.open:
                return label
        return "ok" if self.last_frame_ts is not None else "starting"

    def _open(self, hazard: str, start_ts: float, now: float) -> dict[str, Any] | None:
        if hazard in self.open:
            return None
        self.open[hazard] = {"start_ts": start_ts}
        self._ok_since[hazard] = None
        return {"change": "open", "hazard": hazard, "start_ts": start_ts, "ts": now,
                "note": NOTES[hazard].format(s=now - start_ts)}

    def _close(self, hazard: str, now: float) -> dict[str, Any] | None:
        info = self.open.pop(hazard, None)
        if info is None:
            return None
        return {"change": "close", "hazard": hazard, "start_ts": info["start_ts"], "ts": now, "event_id": info.get("event_id")}

    def _settle(self, hazard: str, faulty: bool, since: float | None, after_s: float, now: float) -> dict[str, Any] | None:
        if faulty:
            self._ok_since[hazard] = None
            if since is not None and now - since >= after_s:
                return self._open(hazard, since, now)
            return None
        if hazard in self.open:
            if self._ok_since.get(hazard) is None:
                self._ok_since[hazard] = now
            if now - self._ok_since[hazard] >= self.cfg.recover_s:
                return self._close(hazard, now)
        return None

    def on_frame(self, frame_bgr: np.ndarray, ts: float) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if self.started_ts is None:
            self.started_ts = ts
        self.last_frame_ts = ts
        lost = self._close("camera_loss", ts)
        if lost:
            out.append(lost)
        thumb = cv2.resize(cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY), (96, 54), interpolation=cv2.INTER_AREA)
        dark = float(thumb.mean()) < self.cfg.dark_luma and float(thumb.std()) < self.cfg.dark_std
        self._dark_since = (self._dark_since if self._dark_since is not None else ts) if dark else None
        change = self._settle("camera_dark", dark, self._dark_since, self.cfg.dark_after_s, ts)
        if change:
            out.append(change)
        same = self._thumb is not None and not dark and np.array_equal(thumb, self._thumb)
        self._same_since = (self._same_since if self._same_since is not None else ts) if same else None
        self._thumb = thumb
        if not dark:  # a black picture is reported as dark, not as frozen
            change = self._settle("camera_frozen", same, self._same_since, self.cfg.frozen_after_s, ts)
            if change:
                out.append(change)
        return out

    def on_tick(self, now: float) -> list[dict[str, Any]]:
        """Call about once a second; this is what notices that frames have stopped."""
        ref = self.last_frame_ts if self.last_frame_ts is not None else self.started_ts
        if ref is None:
            self.started_ts = now
            return []
        if now - ref >= self.cfg.loss_after_s and "camera_loss" not in self.open:
            out = []
            for other in ("camera_frozen", "camera_dark"):  # the feed is gone; the lesser faults no longer apply
                closed = self._close(other, now)
                if closed:
                    out.append(closed)
            self._same_since = self._dark_since = None
            opened = self._open("camera_loss", ref, now)
            return out + ([opened] if opened else [])
        return []

    def cooldown(self, hazard: str, now: float, event_id: str) -> str | None:
        """Returns the earlier event this one repeats, if it is inside the cooldown."""
        last = self._last_alert.get(hazard)
        if last is not None and now - last[0] < self.cfg.cooldown_s:
            return last[1]
        self._last_alert[hazard] = (now, event_id)
        return None
