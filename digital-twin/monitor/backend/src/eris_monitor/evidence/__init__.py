"""Evidence: the frames around an alert, kept with a hash so they can be checked later.

When an alert is raised, the snapshot nearest the event start is written at once; the clip
from ``evidence_pre_s`` before to ``evidence_post_s`` after is written when the post-roll has
passed. Each file's SHA-256 goes into the provenance graph, so an exported file can be shown
to be the one recorded.
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any

import numpy as np

from ..schemas import T_ALERT_NEW, T_EVIDENCE
from ..util import r3, sha256_file

log = logging.getLogger("eris_monitor.evidence")


class EvidenceWorker:
    name = "evidence"

    def __init__(self, bus, buffer, clock, directory: Path, vessel=None, pre_s: float = 10.0, post_s: float = 10.0) -> None:
        self.bus, self.buffer, self.clock = bus, buffer, clock
        self.dir, self.pre_s, self.post_s = Path(directory), pre_s, post_s
        self.dir.mkdir(parents=True, exist_ok=True)
        self.written = 0


    def start(self) -> None:
        self.bus.subscribe(T_ALERT_NEW, self._on_alert, "evidence.alerts")

    def _publish(self, alert: dict, kind: str, path: Path, extra: dict | None = None) -> None:
        info = {"file": path.name, "sha256": sha256_file(path), "bytes": path.stat().st_size, **(extra or {})}
        self.written += 1
        self.bus.publish(T_EVIDENCE, {"event_id": alert["event_id"], "alert_id": alert["id"], "kind": kind,
                                      "ts": r3(self.clock.now()), "evidence": {kind: info}})

    def _on_alert(self, topic: str, alert: dict[str, Any]) -> None:
        cam = alert.get("camera")
        if not cam:
            return
        snap = self.buffer.nearest(cam, alert["start_ts"]) or self.buffer.latest(cam)
        if snap is not None:
            path = self.dir / f"{alert['id']}_snapshot.jpg"
            path.write_bytes(snap[1])
            self._publish(alert, "snapshot", path, {"frame_ts": r3(snap[0])})
        t = threading.Timer(self.post_s, self._clip, args=(alert,))
        t.daemon = True
        t.start()

    def _clip(self, alert: dict[str, Any]) -> None:
        try:
            import cv2
            import imageio_ffmpeg

            frames = self.buffer.window(alert["camera"], alert["start_ts"] - self.pre_s, alert["start_ts"] + self.post_s)
            if len(frames) < 5:
                return
            imgs = [cv2.cvtColor(cv2.imdecode(np.frombuffer(b, np.uint8), cv2.IMREAD_COLOR), cv2.COLOR_BGR2RGB) for _, b in frames]
            h, w = imgs[0].shape[:2]
            fps = max(1.0, len(imgs) / max(1e-3, frames[-1][0] - frames[0][0]))
            path = self.dir / f"{alert['id']}_clip.mp4"
            writer = imageio_ffmpeg.write_frames(str(path), (w - w % 2, h - h % 2), fps=fps, codec="libx264",
                                                 pix_fmt_out="yuv420p", macro_block_size=2, quality=6)
            writer.send(None)
            for im in imgs:
                writer.send(np.ascontiguousarray(im[: h - h % 2, : w - w % 2]))
            writer.close()
            self._publish(alert, "clip", path, {"frames": len(imgs), "fps": round(fps, 1),
                                                "from_ts": r3(frames[0][0]), "to_ts": r3(frames[-1][0])})
        except Exception as exc:  # evidence is best effort; the alert already stands
            log.warning("could not write clip for %s: %s", alert["id"], exc)
