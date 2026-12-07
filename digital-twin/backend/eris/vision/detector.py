"""Run a YOLO model over a video and write a detection track.

The track is a JSON file the dashboard plays in step with the video: for every sampled
frame, the boxes the model saw, plus the moments the k-of-n rule confirmed a detection.
Everything runs locally (CPU by default; `--device 0` uses an NVIDIA GPU).

    eris vision scan media/eisenhower.mp4 --camera cam1 --model models/yolo11n-marine.pt

The model's class names are mapped onto the twin's five classes. A stock COCO model has
none of them, so it is refused with a clear message instead of producing an empty track.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict
from pathlib import Path

from . import CLASSES
from .confirm import Box, Confirmer

log = logging.getLogger("eris.vision")

ALIASES = {
    "fire": "fire", "flame": "fire", "flames": "fire",
    "smoke": "smoke",
    "spark": "sparks", "sparks": "sparks",
    "water": "water", "leak": "water", "flood": "water", "water_ingress": "water",
    "alarm_beacon": "alarm_beacon", "beacon": "alarm_beacon", "siren": "alarm_beacon", "alarm_light": "alarm_beacon",
}


def class_map(names: dict[int, str]) -> dict[int, str]:
    """Model class id -> twin class, for the classes the twin knows."""
    return {i: ALIASES[n.lower().replace(" ", "_")] for i, n in names.items()
            if n.lower().replace(" ", "_") in ALIASES}


def scan(video: Path, *, camera: str, model_path: str, out: Path, sample_fps: float = 8.0,
         crop: tuple[float, float, float, float] = (0, 0, 1, 1), min_conf: float = 0.25,
         confirm_conf: float = 0.45, k: int = 3, n: int = 5, device: str | None = None,
         imgsz: int = 640) -> dict:
    import cv2  # heavy imports stay local so the API does not need them
    from ultralytics import YOLO

    model = YOLO(model_path)
    cmap = class_map(model.names)
    if not cmap:
        raise SystemExit(
            f"{model_path} knows none of {', '.join(CLASSES)} (its classes: {', '.join(list(model.names.values())[:8])}…). "
            "Use a model fine-tuned for fire and smoke; see docs/camera-watch.md.")

    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise SystemExit(f"cannot open {video}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    step = max(1, round(fps / sample_fps))
    W = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)); H = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    x0, y0, cw, ch = int(crop[0] * W), int(crop[1] * H), int(crop[2] * W), int(crop[3] * H)

    confirmer = Confirmer(k=k, n=n, min_conf=confirm_conf, cooldown_s=1e9)
    frames, confirmed, ms = [], [], []
    idx = 0
    while True:
        ok = cap.grab()
        if not ok:
            break
        if idx % step == 0:
            ok, frame = cap.retrieve()
            if not ok:
                break
            frame = frame[y0:y0 + ch, x0:x0 + cw]
            t = idx / fps
            t0 = time.perf_counter()
            res = model.predict(frame, conf=min_conf, imgsz=imgsz, device=device, verbose=False)[0]
            ms.append((time.perf_counter() - t0) * 1000)
            boxes = []
            for b in res.boxes:
                cid = int(b.cls)
                if cid not in cmap:
                    continue
                x, y, w, h = b.xywhn[0].tolist()
                boxes.append(Box(cmap[cid], round(float(b.conf), 3), (round(x - w / 2, 4), round(y - h / 2, 4), round(w, 4), round(h, 4))))
            frames.append({"t": round(t, 3), "boxes": [asdict(bx) for bx in boxes]})
            for c in confirmer.feed(camera, t, boxes, CLASSES):
                confirmed.append({k_: (round(v, 3) if isinstance(v, float) else v) for k_, v in asdict(c).items()})
                log.info("confirmed %s on %s at %.2fs (first seen %.2fs, conf %.2f)", c.cls, camera, c.t, c.first_t, c.conf)
        idx += 1
    cap.release()

    track = {
        "camera": camera, "video": video.name, "model": Path(model_path).name, "classes": sorted(set(cmap.values())),
        "fps": fps, "sample_fps": round(fps / step, 3), "duration": round(total / fps, 3) if total else None,
        "rule": {"k": k, "n": n, "min_conf": confirm_conf},
        "inference_ms": {"mean": round(sum(ms) / len(ms), 1) if ms else None,
                         "p95": round(sorted(ms)[int(len(ms) * .95) - 1], 1) if ms else None},
        "confirmed": confirmed, "frames": frames,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(track, separators=(",", ":")), encoding="utf-8")
    return {k_: v for k_, v in track.items() if k_ != "frames"} | {"frames": len(frames)}
