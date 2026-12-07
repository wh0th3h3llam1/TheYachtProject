"""Train YOLO11 on the marine incident classes, locally on the GPU.

    python training/train.py --model yolo11n.pt --epochs 60 --name fire-smoke-n
    python training/train.py --model yolo11s.pt --epochs 60 --name fire-smoke-s

The best weights land in training/runs/<name>/weights/best.pt and are copied to
models/<name>.pt, which `eris vision scan --model` accepts.
"""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="yolo11n.pt")
    ap.add_argument("--data", default=str(HERE / "marine.yaml"))
    ap.add_argument("--epochs", type=int, default=60)
    ap.add_argument("--imgsz", type=int, default=640)
    ap.add_argument("--batch", type=int, default=-1, help="-1 picks the largest batch that fits in GPU memory")
    ap.add_argument("--name", required=True)
    ap.add_argument("--device", default="0")
    args = ap.parse_args()

    import yaml
    from ultralytics import YOLO
    # Ultralytics resolves a relative `path` against its own datasets dir, so pin it to this folder.
    cfg = yaml.safe_load(Path(args.data).read_text())
    cfg["path"] = str((Path(args.data).parent / cfg["path"]).resolve())
    (HERE / "runs").mkdir(exist_ok=True)
    args.data = str(HERE / "runs" / f"{args.name}-data.yaml")
    Path(args.data).write_text(yaml.safe_dump(cfg, sort_keys=False))
    model = YOLO(args.model)
    model.train(data=args.data, epochs=args.epochs, imgsz=args.imgsz, batch=args.batch, device=args.device,
                project=str(HERE / "runs"), name=args.name, exist_ok=True, patience=15, workers=4,
                cos_lr=True, close_mosaic=10, plots=True, seed=0, deterministic=False)
    run = HERE / "runs" / args.name
    best = run / "weights" / "best.pt"
    models = HERE.parent / "models"
    models.mkdir(exist_ok=True)
    shutil.copy2(best, models / f"{args.name}.pt")

    metrics = YOLO(best).val(data=args.data, split="test", imgsz=args.imgsz, device=args.device,
                             project=str(HERE / "runs"), name=f"{args.name}-test", exist_ok=True)
    names = metrics.names
    per_class = {names[int(c)]: {"mAP50": round(float(metrics.box.ap50[i]), 3), "mAP50_95": round(float(metrics.box.ap[i]), 3)}
                 for i, c in enumerate(metrics.box.ap_class_index)}
    summary = {"model": args.name, "base": args.model, "epochs": args.epochs,
               "test_mAP50": round(float(metrics.box.map50), 3), "test_mAP50_95": round(float(metrics.box.map), 3),
               "precision": round(float(metrics.box.mp), 3), "recall": round(float(metrics.box.mr), 3),
               "per_class": per_class, "weights": str(models / f"{args.name}.pt")}
    (run / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
