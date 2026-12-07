"""Event-level benchmark on the real video library (data/video/catalog.json).

Each clip is played through the real perception code (rule detectors + the trained YOLO model + the person
model), at the processing rate the system uses, and the detections go through the real event processor
(hysteresis, hot-work suppression). A clip labelled fire/smoke counts as detected if a fire or smoke event is
confirmed; a negative or engine-room clip that confirms one is a false alarm. Measurements are taken once per
frame and replayed for three detector configurations (rules only, model only, both), so the ablation compares
like with like. Writes ml/evaluation/video_benchmark.json and ml/evaluation/video_benchmark_clips.csv.

usage: python ml/evaluation/video_benchmark.py [--fps 3] [--max-s 30] [--cctv] [--labels fire,smoke,negative,engine_room,shipboard_fire]
"""
from __future__ import annotations

import argparse
import copy
import csv
import gzip
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend" / "src"))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from eris_monitor.alerts import load_alarm_policy  # noqa: E402
from eris_monitor.bus import InProcBus  # noqa: E402
from eris_monitor.events import EventProcessor  # noqa: E402
from eris_monitor.perception import AnalyzerConfig, FrameAnalyzer, compose, load_models  # noqa: E402

POSITIVE = {"fire", "smoke", "shipboard_fire"}


def measure_clip(path: Path, analyzer: FrameAnalyzer, fps: float, max_s: float) -> list[dict]:
    cap = cv2.VideoCapture(str(path))
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    step = max(1, int(round(src_fps / fps)))
    out, i = [], 0
    while True:
        ok, frame = cap.read()
        if not ok or i / src_fps > max_s:
            break
        if i % step == 0:
            h, w = frame.shape[:2]
            if w > 640:
                frame = cv2.resize(frame, (640, int(h * 640 / w)))
            out.append(analyzer.measure(frame, i / src_fps))
        i += 1
    cap.release()
    return out


def replay(ms: list[dict], family: str, policy: dict, cfg: AnalyzerConfig) -> dict:
    pol = copy.deepcopy(policy)
    pol["confirmation"]["detectors"] = family
    bus = InProcBus(threaded=False)
    confirmed: list[dict] = []
    bus.subscribe("events/confirmed", lambda t, p: confirmed.append(p), "bench")
    ev = EventProcessor(bus, pol)
    ev.start()
    for k, m in enumerate(ms):
        stmts = [{**c, "id": f"s{k}_{j}", "ts": m["t"]} for j, c in enumerate(compose(m, cfg)[0])]
        bus.publish("perception/cam/detections", {"camera": "cam", "space": "s", "ts": m["t"], "statements": stmts})
    fs = [e for e in confirmed if e["hazard"] in ("fire", "smoke")]
    return {"events": len(fs), "first_s": round(min(e["ts"] for e in fs), 2) if fs else None,
            "hazards": sorted({e["hazard"] for e in fs}), "other": sorted({e["hazard"] for e in confirmed} - {"fire", "smoke"})}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fps", type=float, default=3.0)
    ap.add_argument("--max-s", type=float, default=30.0)
    ap.add_argument("--labels", default="fire,smoke,negative,engine_room,shipboard_fire")
    ap.add_argument("--detector", default=None, help="model name in models/registry.json (default: the active one)")
    ap.add_argument("--cctv", action="store_true", help="only the fixed-CCTV clips (catalog cctv: true); writes *_cctv outputs")
    ap.add_argument("--save-measurements", action="store_true",
                    help="also write every per-frame measurement to ml/evaluation/cache/ (for ml/evaluation/calibrate_threshold.py)")
    args = ap.parse_args()
    cv2.setNumThreads(2)
    catalog = json.loads((ROOT / "data" / "video" / "catalog.json").read_text())["clips"]
    clips = [c for c in catalog if c["label"] in args.labels.split(",") and (ROOT / c["path"]).exists()
             and (not args.cctv or c.get("cctv"))]
    models = load_models(ROOT / "models", threads=int(os.environ.get("BENCH_THREADS", "4")), detector=args.detector)
    policy = load_alarm_policy()
    cfg = AnalyzerConfig()
    rows, t0 = [], time.time()
    sfx = ("_cctv" if args.cctv else "") + (f"_{args.detector}" if args.detector else "")
    cache = None
    if args.save_measurements:
        (ROOT / "ml" / "evaluation" / "cache").mkdir(exist_ok=True)
        cache = gzip.open(ROOT / "ml" / "evaluation" / "cache" / f"measurements{sfx or '_' + str(getattr(models.yolo, 'version', 'active'))}.jsonl.gz",
                          "wt", encoding="utf-8")
    frame_ms: list[float] = []
    for n, c in enumerate(clips, 1):
        an = FrameAnalyzer("rgb", yolo=models.yolo, person=models.person, config=cfg)
        ms = measure_clip(ROOT / c["path"], an, args.fps, args.max_s)
        frame_ms.extend(m["ms"]["total"] for m in ms)
        if cache:
            cache.write(json.dumps({"path": c["path"], "source": c["source"], "label": c["label"], "fps": args.fps,
                                    "measurements": ms}) + "\n")
        row = {"path": c["path"], "source": c["source"], "label": c["label"], "frames": len(ms),
               "seconds": round(ms[-1]["t"], 1) if ms else 0}
        for fam in ("rules", "yolo", "both"):
            r = replay(ms, fam, policy, cfg)
            row[f"{fam}_alarm"] = int(r["events"] > 0)
            row[f"{fam}_first_s"] = r["first_s"]
            row[f"{fam}_hazards"] = "+".join(r["hazards"])
        rows.append(row)
        print(f"[{n}/{len(clips)} {time.time() - t0:.0f}s] {c['label']:15s} rules={row['rules_alarm']} yolo={row['yolo_alarm']} "
              f"both={row['both_alarm']} first={row['both_first_s']}  {c['path'][-50:]}", flush=True)
    if cache:
        cache.close()
    fm = sorted(frame_ms)
    summary = {"detector": getattr(models.yolo, "version", None) if models.yolo else None, "fps": args.fps, "max_s_per_clip": args.max_s, "clips": len(rows),
               "frame_processing_ms": {"frames": len(fm), "median": fm[len(fm) // 2] if fm else None,
                                       "p95": fm[int(len(fm) * 0.95)] if fm else None,
                                       "note": "one frame through rules + fire/smoke model (+ person model when due), one process, "
                                               f"{os.environ.get('BENCH_THREADS', '4')} ONNX threads, laptop CPU"},
               "by_config": {}}
    for fam in ("rules", "yolo", "both"):
        pos = [r for r in rows if r["label"] in POSITIVE]
        neg = [r for r in rows if r["label"] not in POSITIVE]
        lat = sorted(r[f"{fam}_first_s"] for r in pos if r[f"{fam}_alarm"])
        by_label = {}
        for lab in sorted({r["label"] for r in rows}):
            rs = [r for r in rows if r["label"] == lab]
            by_label[lab] = {"clips": len(rs), "alarmed": sum(r[f"{fam}_alarm"] for r in rs)}
        summary["by_config"][fam] = {
            "positive_clips": len(pos), "detected": sum(r[f"{fam}_alarm"] for r in pos),
            "recall": round(sum(r[f"{fam}_alarm"] for r in pos) / max(1, len(pos)), 3),
            "negative_clips": len(neg), "false_alarm_clips": sum(r[f"{fam}_alarm"] for r in neg),
            "false_alarm_rate": round(sum(r[f"{fam}_alarm"] for r in neg) / max(1, len(neg)), 3),
            "negative_minutes": round(sum(r["seconds"] for r in neg) / 60, 1),
            "median_time_to_alarm_s": lat[len(lat) // 2] if lat else None, "by_label": by_label}
    out = ROOT / "ml" / "evaluation" / "local-results"
    out.mkdir(exist_ok=True)
    (out / f"video_benchmark{sfx}.json").write_text(json.dumps(summary, indent=2))
    with open(out / f"video_benchmark{sfx}_clips.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
