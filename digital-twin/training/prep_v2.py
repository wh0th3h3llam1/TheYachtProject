"""Round two: add indoor fire and smoke images to D-Fire.

Sources (all CC BY 4.0 unless noted; credited in training/SOURCES.md):
  - D-Fire (CC0), already laid out by prep_dfire.py
  - IFireSmoke indoor set, 5,000 images (copy at huggingface.co/datasets/Stevebirth/fire-ulm-indoor-fs-grouped)
  - Roboflow "Fire Smoke Indoor" (object-detection-7qn6l/fire-smoke-indoor), 2,500 images
  - Roboflow "Indoor Fire Dataset" (fire-drpsp/indoor-fire-dataset), 1,208 images

Everything is remapped to the twin's ids (0 fire, 1 smoke) and merged into datasets/marine-v2,
keeping each source's own test split as test so the score covers indoor scenes too.

The Roboflow key is read from the ROBOFLOW_API_KEY environment variable and never printed.
"""
from __future__ import annotations

import os
import shutil
import zipfile
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
DS = HERE / "datasets"
OUT = DS / "marine-v2"
TWIN = {"fire": 0, "flame": 0, "smoke": 1}


def roboflow_key() -> str:
    key = os.environ.get("ROBOFLOW_API_KEY")
    if not key and os.name == "nt":
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            key = winreg.QueryValueEx(k, "ROBOFLOW_API_KEY")[0]
    if not key:
        raise SystemExit("Set ROBOFLOW_API_KEY first.")
    return key


def copy_split(src_images: Path, src_labels: Path, split: str, prefix: str, remap: dict[int, int]) -> tuple[int, int]:
    (OUT / "images" / split).mkdir(parents=True, exist_ok=True)
    (OUT / "labels" / split).mkdir(parents=True, exist_ok=True)
    n = boxes = 0
    for img in src_images.iterdir():
        if img.suffix.lower() not in (".jpg", ".jpeg", ".png", ".bmp", ".webp"):
            continue
        lab = src_labels / f"{img.stem}.txt"
        lines = []
        if lab.exists():
            for ln in lab.read_text().splitlines():
                p = ln.split()
                if len(p) != 5 or int(float(p[0])) not in remap:
                    continue
                xywh = [min(max(float(v), 0.0), 1.0) for v in p[1:]]  # a few sources overshoot the frame
                lines.append(" ".join([str(remap[int(float(p[0]))]), *(f"{v:.6f}" for v in xywh)]))
        name = f"{prefix}_{img.stem}"
        shutil.copy2(img, OUT / "images" / split / f"{name}{img.suffix.lower()}")
        (OUT / "labels" / split / f"{name}.txt").write_text("\n".join(lines))
        n += 1
        boxes += len(lines)
    return n, boxes


def remap_from_names(names) -> dict[int, int]:
    items = names.items() if isinstance(names, dict) else enumerate(names)
    return {int(i): TWIN[str(n).lower()] for i, n in items if str(n).lower() in TWIN}


def main() -> None:
    if OUT.exists():
        shutil.rmtree(OUT)
    report = {}

    # 1. D-Fire, already converted to twin ids
    d = DS / "dfire"
    for split in ("train", "val", "test"):
        report[f"dfire/{split}"] = copy_split(d / "images" / split, d / "labels" / split, split, "dfire", {0: 0, 1: 1})

    # 2. IFireSmoke indoor (0 smoke, 1 fire)
    from huggingface_hub import hf_hub_download
    z = hf_hub_download("Stevebirth/fire-ulm-indoor-fs-grouped", "indoor_fs_grouped_yolo_20261016.zip", repo_type="dataset")
    dst = DS / "ifiresmoke"
    if not dst.exists():
        with zipfile.ZipFile(z) as zf:
            zf.extractall(dst)
    root = next(dst.rglob("train")).parent
    for split in ("train", "val", "test"):
        report[f"ifiresmoke/{split}"] = copy_split(root / split / "images", root / split / "labels", split, "ifs", {0: 1, 1: 0})

    # 3. Roboflow indoor sets
    from roboflow import Roboflow
    rf = Roboflow(api_key=roboflow_key())
    # fire-smoke-indoor names its classes "0" and "1"; checked by eye on drawn boxes: 0 is fire, 1 is smoke.
    fixed = {"fire-smoke-indoor": {0: 0, 1: 1}}
    for ws, proj, ver, tag in [("object-detection-7qn6l", "fire-smoke-indoor", 5, "rfi"),
                               ("fire-drpsp", "indoor-fire-dataset", 7, "rfd")]:
        loc = DS / f"rf-{proj}"
        if not loc.exists():
            rf.workspace(ws).project(proj).version(ver).download("yolov11", location=str(loc), overwrite=True)
        names = yaml.safe_load((loc / "data.yaml").read_text())["names"]
        remap = fixed.get(proj) or remap_from_names(names)
        report[f"{proj}/names"] = (str(names), str(remap))
        for split, src in (("train", "train"), ("val", "valid"), ("test", "test")):
            if (loc / src / "images").exists():
                report[f"{proj}/{split}"] = copy_split(loc / src / "images", loc / src / "labels", split, tag, remap)

    for k, v in report.items():
        print(f"{k:32} {v}")


if __name__ == "__main__":
    main()
