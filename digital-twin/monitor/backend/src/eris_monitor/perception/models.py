"""Loads the models the perception service runs, as named by ``models/registry.json``.

The registry has one *active* entry per slot (detector, person, verifier). A model that is
missing simply is not used: the rule detectors always run, so the service starts and raises
alarms on a machine that has no trained weights at all.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger("eris_monitor.perception")

DEFAULT_PROVIDERS = ["CPUExecutionProvider"]


@dataclass
class ModelSet:
    yolo: Any = None
    person: Any = None
    verifier: Any = None

    def info(self) -> dict[str, Any]:
        return {"detector": self.yolo.info() if self.yolo is not None else None,
                "person": self.person.info() if self.person is not None else None,
                "verifier": {"version": self.verifier.version, "name": self.verifier.name, **(self.verifier.info or {})}
                if self.verifier is not None else None}


def read_registry(models_dir: Path) -> dict[str, Any]:
    path = Path(models_dir) / "registry.json"
    if not path.exists():
        return {"models": [], "active": {}, "history": []}
    reg = json.loads(path.read_text(encoding="utf-8"))
    reg.setdefault("models", [])
    reg.setdefault("active", {})
    reg.setdefault("history", [])
    return reg


def _entry(reg: dict[str, Any], name: str | None) -> dict[str, Any] | None:
    return next((m for m in reg["models"] if m.get("name") == name), None) if name else None


def detector_thresholds(models_dir: Path) -> dict[str, float]:
    """Alarm thresholds calibrated for the active detector (registry ``alarm_thresholds``), e.g. {"fire": 0.55}.
    Set by ml/evaluation/calibrate_threshold.py on calibration clips, never on the test clips."""
    reg = read_registry(models_dir)
    entry = _entry(reg, (reg.get("active") or {}).get("detector")) or {}
    thr = entry.get("alarm_thresholds") or {}
    return {k: float(v) for k, v in thr.items() if k in ("fire", "smoke") and isinstance(v, (int, float))}


def apply_detector_thresholds(alarm_policy: dict[str, Any], thresholds: dict[str, float]) -> dict[str, Any]:
    """Put a detector's calibrated on-thresholds into the alarm policy (off-threshold kept below on)."""
    hz = alarm_policy.get("confirmation", {}).get("hazards", {})
    for name, t in thresholds.items():
        if name in hz and 0.0 < t < 1.0:
            hz[name]["on_thr"] = t
            hz[name]["off_thr"] = min(hz[name].get("off_thr", t), round(t - 0.05, 2))
            log.info("alarm threshold for %s set to %.2f (calibrated for the active detector)", name, t)
    return alarm_policy


def load_models(models_dir: Path, providers: list[str] | None = None, threads: int = 0, want_verifier: bool = True,
                want_person: bool = True, detector: str | None = None) -> ModelSet:
    from .yolo import YoloOnnx

    models_dir = Path(models_dir)
    root = models_dir.parent
    reg = read_registry(models_dir)
    active = reg.get("active") or {}
    providers = providers or DEFAULT_PROVIDERS
    out = ModelSet()

    name = detector or active.get("detector")
    entry = _entry(reg, name)
    path = (root / entry["files"]["onnx"]["path"]) if entry else (models_dir / "weights" / f"{name}.onnx" if name else None)
    if path is not None and path.exists():
        try:
            onnx = (entry or {}).get("files", {}).get("onnx", {})
            names = {int(k): str(v) for k, v in (entry or {}).get("class_names", {}).items()} or None
            out.yolo = YoloOnnx(path, providers=providers, threads=threads, conf_floor=0.10,
                                names=names, imgsz=onnx.get("imgsz"))
        except Exception as exc:  # a broken model file must not stop the alarm path
            log.error("could not load detector %s: %s", path, exc)
    elif name:
        log.warning("active detector '%s' has no ONNX file at %s; running rule detectors only", name, path)

    if want_person:
        pname = active.get("person") or "yolo11n-coco"
        pentry = _entry(reg, pname)
        ppath = (root / pentry["files"]["onnx"]["path"]) if pentry else models_dir / "weights" / f"{pname}.onnx"
        if ppath.exists():
            try:
                out.person = YoloOnnx(ppath, providers=providers, threads=threads, conf_floor=0.25, keep={"person"}, max_det=6)
            except Exception as exc:
                log.error("could not load person detector %s: %s", ppath, exc)

    if want_verifier and active.get("verifier"):
        vdir = models_dir / "weights" / "verifier" / active["verifier"]
        if (vdir / "backbone.onnx").exists() and (vdir / "head.json").exists():
            try:
                from .verifier import DinoVerifier

                out.verifier = DinoVerifier(vdir, providers=providers, threads=threads)
            except Exception as exc:
                log.error("could not load verifier %s: %s", vdir, exc)
    return out
