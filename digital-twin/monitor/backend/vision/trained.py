"""Trained fire/smoke detector: YOLO fine-tuned on the D-Fire dataset, run as ONNX through OpenCV DNN.

The model sees one frame at a time, so on its own it can mistake orange paint for fire
or grey pipes for smoke. In the pipeline its boxes only count where the scene is
actually moving (a fixed camera always sees real fire and smoke move). The classical
detectors stay alongside it as an explainable cross-check; the pipeline takes the
stronger of the two signals.
"""

import json
from pathlib import Path

import cv2
import numpy as np

MODELS_DIR = Path(__file__).resolve().parents[1] / "models"
MODEL_PATH = MODELS_DIR / "fire_smoke_yolo.onnx"
METRICS_PATH = MODELS_DIR / "metrics.json"
INPUT_SIZE = 640


def _class_names() -> dict[int, str]:
    try:
        classes = json.loads(METRICS_PATH.read_text(encoding="utf-8")).get("classes", {})
        names = {int(k): str(v).lower() for k, v in classes.items()}
        if names:
            return names
    except (OSError, ValueError):
        pass
    return {0: "smoke", 1: "fire"}  # D-Fire's documented order


def model_info() -> dict | None:
    if not MODEL_PATH.exists():
        return None
    try:
        metrics = json.loads(METRICS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        metrics = {}
    return {"path": MODEL_PATH.name, "model": metrics.get("model"), "dataset": metrics.get("dataset"),
            "test": metrics.get("test"), "classes": _class_names()}


class TrainedFireSmokeDetector:
    name = "Fire/smoke (YOLO fine-tuned on D-Fire, ONNX)"
    EVERY_N_FRAMES = 2
    MIN_CONF = 0.25

    def __init__(self):
        self.net = None
        self.names = _class_names()
        if MODEL_PATH.exists():
            try:
                self.net = cv2.dnn.readNetFromONNX(str(MODEL_PATH))
            except cv2.error:
                self.net = None
        self.counter = 0
        self.last: dict[str, tuple[float, tuple | None]] = {"fire": (0.0, None), "smoke": (0.0, None)}

    @property
    def available(self) -> bool:
        return self.net is not None

    def _infer(self, bgr: np.ndarray):
        h, w = bgr.shape[:2]
        scale = min(INPUT_SIZE / w, INPUT_SIZE / h)
        nw, nh = int(round(w * scale)), int(round(h * scale))
        dx, dy = (INPUT_SIZE - nw) // 2, (INPUT_SIZE - nh) // 2
        canvas = np.full((INPUT_SIZE, INPUT_SIZE, 3), 114, np.uint8)
        canvas[dy:dy + nh, dx:dx + nw] = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
        blob = cv2.dnn.blobFromImage(canvas, 1 / 255.0, (INPUT_SIZE, INPUT_SIZE), swapRB=True, crop=False)
        self.net.setInput(blob)
        out = self.net.forward()[0]  # (4 + num_classes, 8400)
        out = out.T
        class_scores = out[:, 4:]
        cls = class_scores.argmax(axis=1)
        conf = class_scores.max(axis=1)
        keep = conf >= self.MIN_CONF
        best: dict[str, tuple[float, tuple | None]] = {"fire": (0.0, None), "smoke": (0.0, None)}
        if not keep.any():
            return best
        cx, cy, bw, bh = out[keep, 0], out[keep, 1], out[keep, 2], out[keep, 3]
        x = (cx - bw / 2 - dx) / scale
        y = (cy - bh / 2 - dy) / scale
        boxes = np.stack([x, y, bw / scale, bh / scale], axis=1)
        conf, cls = conf[keep], cls[keep]
        indices = cv2.dnn.NMSBoxes(boxes.tolist(), conf.tolist(), self.MIN_CONF, 0.45)
        for i in np.array(indices).flatten():
            name = self.names.get(int(cls[i]))
            if name in best and float(conf[i]) > best[name][0]:
                bx, by, bw_, bh_ = boxes[i]
                bx, by = max(0, int(bx)), max(0, int(by))
                best[name] = (float(conf[i]), (bx, by, int(min(bw_, w - bx)), int(min(bh_, h - by))))
        return best

    def detect(self, bgr: np.ndarray):
        """Returns {"fire": (confidence, box), "smoke": (confidence, box)} in bgr's pixel space."""
        if self.net is None:
            return self.last
        self.counter += 1
        if self.counter % self.EVERY_N_FRAMES == 1 or self.EVERY_N_FRAMES == 1:
            self.last = self._infer(bgr)
        return self.last


def motion_inside(motion_mask: np.ndarray, box) -> float:
    if box is None:
        return 0.0
    x, y, w, h = box
    patch = motion_mask[y:y + h, x:x + w]
    return float(np.count_nonzero(patch)) / patch.size if patch.size else 0.0
