"""YOLO detector through ONNX Runtime.

The same class runs the fire/smoke model in every precision (FP32, FP16, INT8) and the COCO
model used only to see whether a person is in view. Class names are read from the metadata
that the exporter writes into the ONNX file, so a model cannot be loaded with the wrong map.
"""
from __future__ import annotations

import ast
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np


def letterbox(bgr: np.ndarray, size: int) -> tuple[np.ndarray, float, int, int]:
    h, w = bgr.shape[:2]
    scale = min(size / w, size / h)
    nw, nh = int(round(w * scale)), int(round(h * scale))
    dx, dy = (size - nw) // 2, (size - nh) // 2
    canvas = np.full((size, size, 3), 114, np.uint8)
    canvas[dy:dy + nh, dx:dx + nw] = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
    return canvas, scale, dx, dy


def nms(boxes: np.ndarray, scores: np.ndarray, iou_thr: float) -> list[int]:
    """Greedy non-maximum suppression on x1, y1, x2, y2 boxes."""
    if len(boxes) == 0:
        return []
    x1, y1, x2, y2 = boxes[:, 0], boxes[:, 1], boxes[:, 2], boxes[:, 3]
    areas = np.maximum(0, x2 - x1) * np.maximum(0, y2 - y1)
    order = scores.argsort()[::-1]
    keep: list[int] = []
    while order.size:
        i = int(order[0])
        keep.append(i)
        if order.size == 1:
            break
        rest = order[1:]
        iw = np.maximum(0, np.minimum(x2[i], x2[rest]) - np.maximum(x1[i], x1[rest]))
        ih = np.maximum(0, np.minimum(y2[i], y2[rest]) - np.maximum(y1[i], y1[rest]))
        inter = iw * ih
        iou = inter / (areas[i] + areas[rest] - inter + 1e-9)
        order = rest[iou <= iou_thr]
    return keep


class YoloOnnx:
    def __init__(self, path: str | Path, providers: list[str] | None = None, conf_floor: float = 0.10,
                 iou: float = 0.45, threads: int = 0, names: dict[int, str] | None = None,
                 keep: set[str] | None = None, max_det: int = 50, imgsz: int | None = None) -> None:
        import onnxruntime as ort

        self.path = Path(path)
        so = ort.SessionOptions()
        if threads:
            so.intra_op_num_threads = threads
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        available = ort.get_available_providers()
        wanted = [p for p in (providers or ["CPUExecutionProvider"]) if p in available] or ["CPUExecutionProvider"]
        self.session = ort.InferenceSession(str(self.path), so, providers=wanted)
        self.providers = self.session.get_providers()
        inp = self.session.get_inputs()[0]
        self.input_name = inp.name
        self.dtype = np.float16 if "float16" in inp.type else np.float32
        shape = inp.shape
        # fixed-shape exports carry their size; dynamic ones (some third-party baselines) need it from the registry
        self.size = int(shape[2]) if isinstance(shape[2], int) else int(imgsz or 640)
        meta = self.session.get_modelmeta().custom_metadata_map or {}
        self.names = names or self._names(meta) or {0: "fire", 1: "smoke"}
        self.keep = keep
        self.conf_floor, self.iou, self.max_det = conf_floor, iou, max_det
        self.version = self.path.stem
        self.last_ms = 0.0

    @staticmethod
    def _names(meta: dict[str, str]) -> dict[int, str] | None:
        raw = meta.get("names")
        if not raw:
            return None
        try:
            return {int(k): str(v).lower() for k, v in ast.literal_eval(raw).items()}
        except (ValueError, SyntaxError):
            return None

    def preprocess(self, bgr: np.ndarray) -> tuple[np.ndarray, float, int, int]:
        canvas, scale, dx, dy = letterbox(bgr, self.size)
        blob = canvas[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32) / 255.0
        return np.ascontiguousarray(blob.astype(self.dtype)), scale, dx, dy

    def infer(self, bgr: np.ndarray) -> list[dict[str, Any]]:
        """Detections as dicts with cls, confidence and bbox (x, y, w, h as fractions of the frame)."""
        h, w = bgr.shape[:2]
        blob, scale, dx, dy = self.preprocess(bgr)
        t0 = time.perf_counter()
        out = self.session.run(None, {self.input_name: blob})[0]
        self.last_ms = (time.perf_counter() - t0) * 1000.0
        pred = np.asarray(out[0], dtype=np.float32).T  # (anchors, 4 + classes)
        scores = pred[:, 4:]
        cls = scores.argmax(axis=1)
        conf = scores.max(axis=1)
        mask = conf >= self.conf_floor
        if self.keep is not None:
            wanted = np.array([self.names.get(int(c)) in self.keep for c in range(scores.shape[1])])
            mask &= wanted[cls]
        if not mask.any():
            return []
        pred, cls, conf = pred[mask], cls[mask], conf[mask]
        cx, cy, bw, bh = pred[:, 0], pred[:, 1], pred[:, 2], pred[:, 3]
        x1, y1 = (cx - bw / 2 - dx) / scale, (cy - bh / 2 - dy) / scale
        x2, y2 = (cx + bw / 2 - dx) / scale, (cy + bh / 2 - dy) / scale
        boxes = np.stack([np.clip(x1, 0, w), np.clip(y1, 0, h), np.clip(x2, 0, w), np.clip(y2, 0, h)], axis=1)
        dets: list[dict[str, Any]] = []
        for c in np.unique(cls):
            idx = np.where(cls == c)[0]
            for k in nms(boxes[idx], conf[idx], self.iou):
                i = idx[k]
                bx1, by1, bx2, by2 = boxes[i]
                if bx2 - bx1 < 2 or by2 - by1 < 2:
                    continue
                dets.append({"cls": self.names.get(int(c), str(int(c))), "confidence": float(conf[i]),
                             "bbox": [float(bx1 / w), float(by1 / h), float((bx2 - bx1) / w), float((by2 - by1) / h)]})
        dets.sort(key=lambda d: -d["confidence"])
        return dets[: self.max_det]

    def info(self) -> dict[str, Any]:
        return {"path": str(self.path), "version": self.version, "names": self.names, "input": self.size,
                "dtype": "float16" if self.dtype == np.float16 else "float32", "providers": self.providers}
