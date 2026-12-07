"""Train the YOLO11 fire/smoke detector on one or more image sets and record the run.

    python ml/training/train_detector.py --name fs-v1-dfire  --sets dfire
    python ml/training/train_detector.py --name fs-v2-indoor --sets dfire,ifiresmoke

Each set is a folder under data/images/<set_id> with images/{train,val,test} and labels/...
(class ids 0 = fire, 1 = smoke). Only the train and val splits are used here; test splits are
scored by eval_detector.py so the same code scores every model on every test set.

Outputs:
  ml/training/runs/<name>/            Ultralytics run folder (curves, results.csv, weights)
  models/weights/<name>.pt|.onnx   best checkpoint and its ONNX export (static 1x3x640x640)
  models/registry.json             one entry per trained model (data, settings, hashes, metrics)
  mlruns/                          MLflow run with parameters, per-epoch metrics and artefacts
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import platform
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
IMAGES = ROOT / "data" / "images"
RUNS = ROOT / "ml" / "training" / "runs"
WEIGHTS = ROOT / "models" / "weights"
REGISTRY = ROOT / "models" / "registry.json"
NAMES = {0: "fire", 1: "smoke"}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def count_split(set_id: str, split: str) -> int:
    d = IMAGES / set_id / "images" / split
    return sum(1 for p in d.iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".bmp", ".webp")) if d.exists() else 0


def write_data_yaml(name: str, sets: list[str]) -> tuple[Path, dict]:
    import yaml

    train = [str(IMAGES / s / "images" / "train") for s in sets if count_split(s, "train")]
    val = [str(IMAGES / s / "images" / "val") for s in sets if count_split(s, "val")]
    if not train or not val:
        raise SystemExit(f"no train/val images found for sets {sets}")
    counts = {s: {sp: count_split(s, sp) for sp in ("train", "val", "test")} for s in sets}
    RUNS.mkdir(parents=True, exist_ok=True)
    path = RUNS / f"{name}-data.yaml"
    path.write_text(yaml.safe_dump({"train": train, "val": val, "names": NAMES}, sort_keys=False))
    return path, counts


def update_registry(entry: dict) -> None:
    reg = json.loads(REGISTRY.read_text()) if REGISTRY.exists() else {"models": []}
    reg["models"] = [m for m in reg["models"] if m["name"] != entry["name"]] + [entry]
    REGISTRY.parent.mkdir(parents=True, exist_ok=True)
    REGISTRY.write_text(json.dumps(reg, indent=2))


def lower_priority() -> None:
    """Below-normal priority for this process; the data-loader processes it starts inherit it."""
    try:
        import psutil

        psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS if platform.system() == "Windows" else 10)
    except Exception as exc:  # never a reason not to train
        print(f"could not lower priority: {exc}")


def light_trainer(val_workers: int):
    """A detection trainer whose validation loader uses a small, fixed number of processes.

    Ultralytics gives the validation loader twice the training workers. On Windows every loader
    process loads the CUDA libraries and reserves roughly 0.7-1 GB, so 8 workers meant 24
    processes and about 20 GB. The training recipe itself is unchanged.
    """
    from ultralytics.models.yolo.detect import DetectionTrainer

    class LightTrainer(DetectionTrainer):
        def get_dataloader(self, dataset_path, batch_size=16, rank=0, mode="train"):
            if mode == "train":
                return super().get_dataloader(dataset_path, batch_size, rank, mode)
            keep = self.args.workers
            self.args.workers = max(1, val_workers // 2)  # the parent class doubles it again
            try:
                return super().get_dataloader(dataset_path, batch_size, rank, mode)
            finally:
                self.args.workers = keep

    return LightTrainer


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--sets", required=True, help="comma-separated set ids under data/images")
    ap.add_argument("--base", default=str(WEIGHTS / "base" / "yolo11n.pt"))
    ap.add_argument("--epochs", type=int, default=50)
    ap.add_argument("--imgsz", type=int, default=640)
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--workers", type=int, default=3, help="data-loader processes for training")
    ap.add_argument("--val-workers", type=int, default=2, help="data-loader processes for validation")
    ap.add_argument("--patience", type=int, default=15)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--device", default="0")
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--trained-on", default=None, help="with --finalize-only: the hardware the run was trained on, e.g. 'NVIDIA L4 (Colab)'")
    ap.add_argument("--finalize-only", action="store_true",
                    help="skip training; export, register and log a run that has already finished")
    ap.add_argument("--normal-priority", action="store_true",
                    help="by default the run and its loader processes are below normal priority, so the desktop stays usable")
    args = ap.parse_args()
    if not args.normal_priority:
        lower_priority()

    try:
        import mlflow
    except ImportError:   # optional: the registry entry is the record, MLflow only mirrors it
        mlflow = None
    import torch
    import ultralytics
    from ultralytics import YOLO

    sets = [s.strip() for s in args.sets.split(",") if s.strip()]
    data_yaml, counts = write_data_yaml(args.name, sets)
    run_dir = RUNS / args.name
    t0 = time.time()

    last = run_dir / "weights" / "last.pt"
    # Epochs after which the run was interrupted and continued from its last checkpoint. Kept in
    # a file next to the run because a run can be interrupted more than once.
    resume_file = run_dir / "resumes.json"
    resumes: list[int] = json.loads(resume_file.read_text()) if resume_file.exists() else []
    if args.finalize_only:
        pass
    elif args.resume and last.exists():
        done = run_dir / "results.csv"
        resumes.append(max(0, sum(1 for _ in done.open()) - 1) if done.exists() else 0)
        resume_file.write_text(json.dumps(resumes))
        model = YOLO(str(last))
        # Hyper-parameters come from the checkpoint. Only the number of data-loader processes is
        # taken from the command line, so a resumed run can be made lighter on the machine.
        model.train(trainer=light_trainer(args.val_workers), resume=True, workers=args.workers)
    else:
        model = YOLO(args.base)
        model.train(trainer=light_trainer(args.val_workers), data=str(data_yaml), epochs=args.epochs, imgsz=args.imgsz,
                    batch=args.batch, device=args.device,
                    project=str(RUNS), name=args.name, exist_ok=True, patience=args.patience, workers=args.workers,
                    cos_lr=True, close_mosaic=10, plots=True, seed=args.seed, deterministic=True, verbose=False)
    wall_minutes = (time.time() - t0) / 60

    best = run_dir / "weights" / "best.pt"
    WEIGHTS.mkdir(parents=True, exist_ok=True)
    pt = WEIGHTS / f"{args.name}.pt"
    shutil.copy2(best, pt)
    onnx_src = Path(YOLO(str(best)).export(format="onnx", imgsz=args.imgsz, opset=17, simplify=True, dynamic=False))
    onnx = WEIGHTS / f"{args.name}.onnx"
    shutil.copy2(onnx_src, onnx)

    rows = list(csv.DictReader((run_dir / "results.csv").open()))
    rows = [{k.strip(): v.strip() for k, v in r.items()} for r in rows]
    key = "metrics/mAP50(B)"
    best_row = max(rows, key=lambda r: float(r[key]))
    # Training time from the per-epoch log, so an interrupted run reports all of it. The
    # "time" column is cumulative and may restart from zero after a resume.
    seconds, prev = 0.0, 0.0
    for r in rows:
        t = float(r["time"])
        seconds += (t - prev) if t >= prev else t
        prev = t
    minutes = seconds / 60 if seconds else wall_minutes
    val = {"mAP50": float(best_row["metrics/mAP50(B)"]), "mAP50_95": float(best_row["metrics/mAP50-95(B)"]),
           "precision": float(best_row["metrics/precision(B)"]), "recall": float(best_row["metrics/recall(B)"])}

    entry = {
        "name": args.name,
        "task": "detect",
        "classes": NAMES,
        "architecture": Path(args.base).stem,
        "base_weights_sha256": sha256(Path(args.base)),
        "train_sets": sets,
        "image_counts": counts,
        "settings": {"epochs_requested": args.epochs, "epochs_run": len(rows), "best_epoch": int(float(best_row["epoch"])),
                     "imgsz": args.imgsz, "batch": args.batch, "seed": args.seed, "patience": args.patience,
                     "optimizer": "Ultralytics auto", "cos_lr": True, "close_mosaic": 10,
                     "resumed_after_epochs": resumes,
                     "augmentation": "Ultralytics defaults (mosaic, hsv, flip, scale, translate)"},
        "val_at_best_epoch": val,
        "files": {"pt": {"path": str(pt.relative_to(ROOT)).replace("\\", "/"), "sha256": sha256(pt)},
                  "onnx": {"path": str(onnx.relative_to(ROOT)).replace("\\", "/"), "sha256": sha256(onnx),
                           "opset": 17, "input": f"1x3x{args.imgsz}x{args.imgsz} float32 RGB 0..1"}},
        "trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "train_minutes": round(minutes, 1),
        "environment": {"gpu": args.trained_on or (torch.cuda.get_device_name(0) if torch.cuda.is_available() else "cpu"),
                        "torch": torch.__version__, "ultralytics": ultralytics.__version__,
                        "python": platform.python_version(), "os": platform.platform()},
        "status": "candidate",
    }

    try:
        if mlflow is None:
            raise RuntimeError("mlflow is not installed")
        log_mlflow(mlflow, entry, rows, sets, args, resumes, val, run_dir, pt, onnx)
    except Exception as exc:  # the experiment log is a convenience; the registry is the record
        print(f"MLflow logging failed, registry is still written: {exc}")
    update_registry(entry)
    (run_dir / "summary.json").write_text(json.dumps(entry, indent=2))
    print(json.dumps({"name": args.name, "val": val, "minutes": round(minutes, 1), "epochs_run": len(rows)}, indent=2))


def log_mlflow(mlflow, entry, rows, sets, args, resumes, val, run_dir, pt, onnx) -> None:
    # The file store is deprecated in current MLflow; use the SQLite store in the project root.
    mlflow.set_tracking_uri(f"sqlite:///{(ROOT / 'mlflow.db').as_posix()}")
    mlflow.set_experiment("fire-smoke-detector")
    with mlflow.start_run(run_name=args.name) as run:
        mlflow.log_params({"sets": ",".join(sets), "base": Path(args.base).name,
                           "resumed_after_epochs": ",".join(map(str, resumes)) or "none",
                           **{k: v for k, v in entry["settings"].items() if not isinstance(v, (dict, list))}})
        for r in rows:
            step = int(float(r["epoch"]))
            for k, v in r.items():
                if k in ("epoch", "time") or v == "":
                    continue
                try:
                    mlflow.log_metric(k.replace("(B)", "").replace("/", "_"), float(v), step=step)
                except ValueError:
                    pass
        mlflow.log_metrics({f"best_val_{k}": v for k, v in val.items()})
        for art in ("results.csv", "results.png", "confusion_matrix.png", "BoxPR_curve.png", "args.yaml"):
            if (run_dir / art).exists():
                mlflow.log_artifact(str(run_dir / art))
        mlflow.log_artifact(str(pt))
        mlflow.log_artifact(str(onnx))
        entry["mlflow_run_id"] = run.info.run_id


if __name__ == "__main__":
    main()
