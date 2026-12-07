"""Second-stage verifier for YOLO candidates.

The detector proposes a box; the verifier looks only at that box (with some context around
it) and answers one question: does this crop really show fire, or smoke? It is a frozen
DINOv2 ViT-S/14 image encoder followed by a small logistic classifier per class, trained on
true detections and on the detector's own false alarms. It can only remove a candidate, never
add one, so the worst it can do is miss something the detector found.

Files (written by ml/ml/training/train_verifier.py):

    models/weights/verifier/<name>/backbone.onnx   image -> feature vector
    models/weights/verifier/<name>/head.json       per-class weights, bias, temperature, scaling
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import cv2
import numpy as np

IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], np.float32)
IMAGENET_STD = np.array([0.229, 0.224, 0.225], np.float32)


def crop_square(frame_bgr: np.ndarray, bbox, pad: float = 0.2, size: int = 224) -> np.ndarray:
    """A square crop centred on the box, widened by ``pad`` on every side, resized to ``size``."""
    h, w = frame_bgr.shape[:2]
    bw, bh = bbox[2] * w, bbox[3] * h
    cx, cy = bbox[0] * w + bw / 2, bbox[1] * h + bh / 2
    side = int(round(max(24.0, max(bw, bh) * (1 + 2 * pad))))
    x0, y0 = int(round(cx - side / 2)), int(round(cy - side / 2))
    x1, y1 = x0 + side, y0 + side
    left, top, right, bottom = max(0, -x0), max(0, -y0), max(0, x1 - w), max(0, y1 - h)
    crop = frame_bgr[max(0, y0):min(h, y1), max(0, x0):min(w, x1)]
    if crop.size == 0:
        crop = frame_bgr
    elif left or top or right or bottom:
        crop = cv2.copyMakeBorder(crop, top, bottom, left, right, cv2.BORDER_REPLICATE)
    interp = cv2.INTER_AREA if crop.shape[0] > size else cv2.INTER_CUBIC
    return cv2.resize(crop, (size, size), interpolation=interp)


def to_tensor(crops_bgr: list[np.ndarray]) -> np.ndarray:
    x = np.stack(crops_bgr).astype(np.float32)[..., ::-1] / 255.0  # BGR -> RGB
    return np.ascontiguousarray(((x - IMAGENET_MEAN) / IMAGENET_STD).transpose(0, 3, 1, 2))


class Verifier:
    name, version = "none", ""

    def score(self, frame_bgr: np.ndarray, bbox, cls: str) -> float | None:
        return None


class DinoVerifier(Verifier):
    name = "dinov2-vits14+logistic"

    def __init__(self, directory: str | Path, providers: list[str] | None = None, threads: int = 0) -> None:
        import onnxruntime as ort

        self.dir = Path(directory)
        self.version = self.dir.name
        head = json.loads((self.dir / "head.json").read_text(encoding="utf-8"))
        so = ort.SessionOptions()
        if threads:
            so.intra_op_num_threads = threads
        available = ort.get_available_providers()
        wanted = [p for p in (providers or ["CPUExecutionProvider"]) if p in available] or ["CPUExecutionProvider"]
        self.session = ort.InferenceSession(str(self.dir / "backbone.onnx"), so, providers=wanted)
        self.input_name = self.session.get_inputs()[0].name
        self.size, self.pad = int(head.get("input", 224)), float(head.get("pad", 0.2))
        self.mean = np.array(head["feature_mean"], np.float32)
        self.std = np.array(head["feature_std"], np.float32)
        self.heads = {c: (np.array(v["w"], np.float32), float(v["b"]), float(v.get("temperature", 1.0)))
                      for c, v in head["classes"].items()}
        self.info = {k: head.get(k) for k in ("backbone", "feature", "trained_at", "metrics")}
        self.last_ms = 0.0

    def embed(self, crops_bgr: list[np.ndarray]) -> np.ndarray:
        return np.concatenate([np.asarray(self.session.run(None, {self.input_name: to_tensor([c])})[0], np.float32)
                               for c in crops_bgr], axis=0)

    def probability(self, feature: np.ndarray, cls: str) -> float | None:
        if cls not in self.heads:
            return None
        w, b, temp = self.heads[cls]
        z = (feature - self.mean) / self.std
        logit = (float(z @ w) + b) / max(temp, 1e-6)
        return 1.0 / (1.0 + math.exp(-max(-40.0, min(40.0, logit))))

    def score(self, frame_bgr: np.ndarray, bbox, cls: str) -> float | None:
        if cls not in self.heads:
            return None
        feature = self.embed([crop_square(frame_bgr, bbox, self.pad, self.size)])[0]
        return self.probability(feature, cls)
