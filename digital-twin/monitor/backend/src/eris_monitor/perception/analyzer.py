"""One camera's detectors.

``measure`` runs the detectors on a frame and returns plain numbers: every rule score, every
YOLO box with its raw confidence, the verifier's opinion of each box, and the people in view.
``compose`` turns a measurement into the detections that get published.

Keeping the two apart means a recorded measurement can be replayed with other settings
(rules only, YOLO only, verifier on or off, attended or unattended) without running the
detectors again. The ablations in the evaluation are done that way.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

from ..util import r4
from .rules import RULE_VERSION, RuleSet, motion_inside, ramp

RULE_DETECTORS = {"smoke": "rules.smoke", "fire": "rules.fire", "leak": "rules.leak", "overheating": "rules.hotspot"}
YOLO_DETECTOR = "yolo.fire_smoke"
PERSON_DETECTOR = "yolo.person"
# In a synthetic scene the drawn worker is announced by the scene generator itself, because the
# pre-trained person model does not reliably recognise a drawn figure. Those statements carry
# this detector name so they can never be mistaken for a real detection.
SIM_PERSON_DETECTOR = "sim.person"
MOTION_DETECTOR = "rules.motion"


@dataclass
class AnalyzerConfig:
    process_width: int = 640
    rule_floor: float = 0.15           # rule scores below this are not published
    yolo_floor: float = 0.20           # YOLO confidences below this are not published
    yolo_top_k: int = 2                # boxes kept per class and frame
    yolo_motion_gate: bool = False     # multiply YOLO confidence by how much of the box is moving
    use_rules: bool = True
    use_yolo: bool = True
    use_verifier: bool = True
    verifier_veto: float = 0.35        # a YOLO box the verifier scores below this is dropped
    verifier_min_conf: float = 0.20    # only boxes at or above this confidence are sent to the verifier
    person_floor: float = 0.35
    person_every_s: float = 1.0        # look for people at least this often, and whenever something moves or burns
    person_motion_trigger: float = 0.003
    person_hold_s: float = 1.2         # keep the last person boxes this long between person-detector runs
    attended: bool = True              # people are expected here, so their movement is not "abnormal motion"
    damp_motion_from: float = 0.2      # movement next to detected smoke or fire is part of that hazard:
    damp_motion_full: float = 0.5      # the motion score fades out between these two smoke/fire scores


@dataclass
class Analysis:
    candidates: list[dict[str, Any]]
    measurement: dict[str, Any]
    person_present: bool
    inference_ms: float
    vetoed: int = 0
    extra: dict[str, Any] = field(default_factory=dict)


def _frac(box_px, w: int, h: int) -> list[float] | None:
    if box_px is None:
        return None
    x, y, bw, bh = box_px
    x0, y0 = max(0.0, x / w), max(0.0, y / h)
    return [r4(x0), r4(y0), r4(min(1.0 - x0, bw / w)), r4(min(1.0 - y0, bh / h))]


def _px(box, w: int, h: int) -> tuple[int, int, int, int]:
    return int(box[0] * w), int(box[1] * h), max(1, int(box[2] * w)), max(1, int(box[3] * h))


def compose(m: dict[str, Any], cfg: AnalyzerConfig, versions: dict[str, str] | None = None) -> tuple[list[dict[str, Any]], int]:
    """Detections to publish for one measurement, and how many YOLO boxes the verifier removed."""
    versions = versions or {}
    out: list[dict[str, Any]] = []
    strongest, vetoed = 0.0, 0
    if cfg.use_rules:
        for cls, (score, box) in (m.get("rules") or {}).items():
            if box is not None and score >= cfg.rule_floor:
                out.append({"cls": cls, "confidence": float(score), "bbox": box, "detector": RULE_DETECTORS[cls],
                            "detector_version": RULE_VERSION, "note": None})
                if cls in ("smoke", "fire"):
                    strongest = max(strongest, float(score))
    if cfg.use_yolo:
        for d in m.get("yolo") or []:
            conf = float(d["conf"]) * (float(d.get("gate", 1.0)) if cfg.yolo_motion_gate else 1.0)
            p = d.get("verifier")
            if cfg.use_verifier and p is not None and p < cfg.verifier_veto:
                vetoed += 1
                continue
            if conf >= cfg.yolo_floor:
                out.append({"cls": d["cls"], "confidence": conf, "bbox": d["bbox"], "detector": YOLO_DETECTOR,
                            "detector_version": versions.get("yolo", ""),
                            "note": None if p is None or not cfg.use_verifier else f"verifier {p:.2f}"})
                strongest = max(strongest, conf)
    persons = [p for p in m.get("persons") or [] if p["conf"] >= cfg.person_floor]
    for p in persons:
        simulated = p.get("detector") == SIM_PERSON_DETECTOR
        out.append({"cls": "person", "confidence": float(p["conf"]), "bbox": p["bbox"],
                    "detector": SIM_PERSON_DETECTOR if simulated else PERSON_DETECTOR,
                    "detector_version": "scene-truth" if simulated else versions.get("person", ""),
                    "note": "announced by the scene generator" if simulated else None})
    motion = m.get("motion")
    if cfg.use_rules and motion:
        score, box = motion["ex_person"] if (cfg.attended and persons) else motion["all"]
        # flames and smoke move, and light up what is around them: not a second alarm
        score = float(score) * (1.0 - ramp(strongest, cfg.damp_motion_from, cfg.damp_motion_full))
        if box is not None and score >= cfg.rule_floor:
            out.append({"cls": "abnormal_motion", "confidence": score, "bbox": box, "detector": MOTION_DETECTOR,
                        "detector_version": RULE_VERSION,
                        "note": "person in view" if persons and not cfg.attended else None})
    return out, vetoed


class FrameAnalyzer:
    """Stateful: one instance per camera. ``t`` is the frame time in seconds (any epoch)."""

    def __init__(self, kind: str = "rgb", yolo=None, person=None, verifier=None, config: AnalyzerConfig | None = None) -> None:
        self.kind = kind
        self.cfg = config or AnalyzerConfig()
        self.rules = RuleSet(kind)
        rgb = kind == "rgb"
        self.yolo = yolo if rgb else None       # the fire/smoke model was trained on visible-light images only
        self.person = person if rgb else None
        self.verifier = verifier if rgb else None
        self._persons: list[dict[str, Any]] = []
        self._person_t = -1e18
        self.frames = 0

    @property
    def versions(self) -> dict[str, str]:
        return {"yolo": getattr(self.yolo, "version", "") or "", "person": getattr(self.person, "version", "") or "",
                "verifier": getattr(self.verifier, "version", "") or ""}

    def reset(self) -> None:
        self.rules = RuleSet(self.kind)
        self._persons, self._person_t, self.frames = [], -1e18, 0

    def _small(self, frame: np.ndarray) -> np.ndarray:
        h, w = frame.shape[:2]
        if w <= self.cfg.process_width:
            return frame
        s = self.cfg.process_width / w
        return cv2.resize(frame, (self.cfg.process_width, max(2, int(round(h * s)))), interpolation=cv2.INTER_AREA)

    def measure(self, frame_bgr: np.ndarray, t: float, sim_persons: list | None = None) -> dict[str, Any]:
        """Run the detectors. ``sim_persons`` are figure boxes (fractions of the frame) that a
        synthetic scene reports for this frame; see ``SIM_PERSON_DETECTOR``."""
        cfg = self.cfg
        t0 = time.perf_counter()
        small = self._small(frame_bgr)
        h, w = small.shape[:2]
        ctx = self.rules.prepare(small, t)
        scores = self.rules.scores(ctx)
        rules = {cls: [r4(s), _frac(box, w, h)] for cls, (s, box) in scores.items()}
        t1 = time.perf_counter()

        yolo: list[dict[str, Any]] = []
        ms_verifier = 0.0
        if self.yolo is not None:
            kept: dict[str, int] = {}
            for d in self.yolo.infer(small):  # sorted by confidence, highest first
                if d["cls"] not in ("fire", "smoke") or kept.get(d["cls"], 0) >= cfg.yolo_top_k:
                    continue
                kept[d["cls"]] = kept.get(d["cls"], 0) + 1
                gate = 0.0 if ctx.warming_up else ramp(motion_inside(ctx.motion_mask, _px(d["bbox"], w, h)), 0.01, 0.05)
                p = None
                if self.verifier is not None and d["confidence"] >= cfg.verifier_min_conf:
                    tv = time.perf_counter()
                    p = self.verifier.score(small, d["bbox"], d["cls"])
                    ms_verifier += (time.perf_counter() - tv) * 1000
                yolo.append({"cls": d["cls"], "conf": r4(d["confidence"]), "bbox": [r4(v) for v in d["bbox"]],
                             "gate": r4(gate), "verifier": None if p is None else r4(p)})
        t2 = time.perf_counter()

        persons, ran_person = self._persons, False
        if self.person is not None:
            flame = max(float(rules.get("fire", [0.0])[0]), max((d["conf"] for d in yolo if d["cls"] == "fire"), default=0.0))
            due = (t - self._person_t) >= cfg.person_every_s
            if due or flame >= 0.15 or ctx.motion_ratio >= cfg.person_motion_trigger:
                persons = [{"conf": r4(d["confidence"]), "bbox": [r4(v) for v in d["bbox"]]} for d in self.person.infer(small)[:4]]
                self._persons, self._person_t, ran_person = persons, t, True
            elif (t - self._person_t) > cfg.person_hold_s:
                persons = self._persons = []
        if sim_persons and self.kind == "rgb":
            persons = list(persons) + [{"conf": 0.99, "bbox": [r4(v) for v in b], "detector": SIM_PERSON_DETECTOR} for b in sim_persons]
        t3 = time.perf_counter()

        motion = None
        if self.kind == "rgb":
            boxes = [_px(p["bbox"], w, h) for p in persons if p["conf"] >= cfg.person_floor]
            s_all, b_all = self.rules.motion_residual(ctx, key="all")
            s_ex, b_ex = self.rules.motion_residual(ctx, boxes, key="ex_person")
            motion = {"all": [r4(s_all), _frac(b_all, w, h)], "ex_person": [r4(s_ex), _frac(b_ex, w, h)]}
        t4 = time.perf_counter()
        self.frames += 1
        return {"t": round(float(t), 3), "warming_up": bool(ctx.warming_up), "global_change": bool(ctx.global_change),
                "motion_ratio": r4(ctx.motion_ratio), "rules": rules, "yolo": yolo, "persons": persons,
                "person_ran": ran_person, "motion": motion,
                "ms": {"rules": round((t1 - t0 + t4 - t3) * 1000, 2), "yolo": round((t2 - t1) * 1000 - ms_verifier, 2),
                       "verifier": round(ms_verifier, 2), "person": round((t3 - t2) * 1000, 2),
                       "total": round((t4 - t0) * 1000, 2)}}

    def analyze(self, frame_bgr: np.ndarray, t: float, sim_persons: list | None = None) -> Analysis:
        m = self.measure(frame_bgr, t, sim_persons)
        candidates, vetoed = compose(m, self.cfg, self.versions)
        present = any(p["conf"] >= self.cfg.person_floor for p in m["persons"])
        return Analysis(candidates=candidates, measurement=m, person_present=present, inference_ms=m["ms"]["total"], vetoed=vetoed)
