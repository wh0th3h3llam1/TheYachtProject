"""Evaluate a trained detector on held-out test splits: in-distribution, unseen indoor source,
and real engine-room photographs with no fire (false positives where the system will run).

usage: eval_detector.py --name fs-v1-dfire [--sets dfire,home_fire,isfire,indoor_fire_smoke,ifiresmoke] [--conf 0.25]
Writes ml/evaluation/detector_<name>.json. Every number is measured by this script.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
IMAGES = ROOT / "data" / "images"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--sets", default="dfire,home_fire,isfire,indoor_fire_smoke,ifiresmoke")
    ap.add_argument("--negatives", default="commons_engine_rooms")
    ap.add_argument("--conf", type=float, default=0.25)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--weights", default=None, help="weights file (default models/weights/<name>.pt); an .onnx baseline works too")
    ap.add_argument("--imgsz", type=int, default=640, help="must match a fixed-shape ONNX export, e.g. 320")
    args = ap.parse_args()
    from ultralytics import YOLO

    weights = Path(args.weights) if args.weights else ROOT / "models" / "weights" / f"{args.name}.pt"
    model = YOLO(str(weights), task="detect")
    onnx = weights.suffix == ".onnx"  # static ONNX exports take one image at a time
    out = {"model": args.name, "weights": str(weights.relative_to(ROOT)) if weights.is_relative_to(ROOT) else str(weights),
           "imgsz": args.imgsz, "evaluated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "split": "test", "sets": {}, "negatives": {}}
    tmp = ROOT / "ml" / "training" / "runs" / "eval"
    tmp.mkdir(parents=True, exist_ok=True)
    for s in [x for x in args.sets.split(",") if x]:
        test = IMAGES / s / "images" / "test"
        if not test.exists():
            continue
        yaml = tmp / f"{s}.yaml"
        yaml.write_text(f"path: {(IMAGES / s).as_posix()}\ntrain: images/test\nval: images/test\ntest: images/test\n"
                        f"names: {{0: fire, 1: smoke}}\n")
        m = model.val(data=str(yaml), split="test", imgsz=args.imgsz, batch=1 if onnx else 32, workers=args.workers, plots=False,
                      project=str(tmp), name=s, exist_ok=True, verbose=False)
        per = {n: {"mAP50": round(float(m.box.ap50[i]), 4), "mAP50_95": round(float(m.box.ap[i]), 4)}
               for i, n in enumerate(["fire", "smoke"]) if i < len(m.box.ap50)}
        out["sets"][s] = {"images": len(list(test.glob("*.jpg"))), "mAP50": round(float(m.box.map50), 4),
                          "mAP50_95": round(float(m.box.map), 4), "precision": round(float(m.box.mp), 4),
                          "recall": round(float(m.box.mr), 4), "per_class": per}
        print(s, out["sets"][s])
    neg = IMAGES / args.negatives / "images" / "test"
    if neg.exists():
        files = sorted(neg.glob("*.jpg"))
        hits = 0
        for i in range(0, len(files), 32):
            for r in model.predict([str(f) for f in files[i:i + 32]], conf=args.conf, imgsz=args.imgsz, verbose=False):
                hits += int(len(r.boxes) > 0)
        out["negatives"][args.negatives] = {"images": len(files), "conf": args.conf, "images_with_a_detection": hits,
                                            "false_positive_image_rate": round(hits / max(1, len(files)), 4)}
        print(out["negatives"])
    dest = ROOT / "ml" / "evaluation" / f"detector_{args.name}.json"
    dest.parent.mkdir(exist_ok=True)
    dest.write_text(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
