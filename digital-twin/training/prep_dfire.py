"""Download D-Fire (CC0, 21,527 images, YOLO labels) and lay it out for Ultralytics.

D-Fire classes: 0 = smoke, 1 = fire. The twin's class ids (see marine.yaml) are
0 fire, 1 smoke, 2 alarm_beacon, 3 sparks, 4 water, so labels are remapped here.

    python training/prep_dfire.py --out training/datasets/dfire
"""
from __future__ import annotations

import argparse
import zlib
from pathlib import Path

REMAP = {0: 1, 1: 0}  # D-Fire smoke -> 1, fire -> 0
REPO = "badsaarow/d-fire"  # mirror of github.com/gaiasd/DFireDataset (same 17,221 + 4,306 split)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="training/datasets/dfire")
    ap.add_argument("--val-every", type=int, default=10, help="every Nth train image goes to val")
    args = ap.parse_args()
    import pyarrow.parquet as pq
    from huggingface_hub import snapshot_download

    local = Path(snapshot_download(REPO, repo_type="dataset", allow_patterns=["data/*.parquet"]))
    out = Path(args.out)
    counts = {"train": 0, "val": 0, "test": 0, "boxes": 0, "skipped": 0}
    for pfile in sorted((local / "data").glob("*.parquet")):
        split_src = "test" if pfile.name.startswith("test") else "train"
        table = pq.read_table(pfile)
        for row in table.to_pylist():
            name = Path(row["filename"]).stem
            split = split_src
            if split_src == "train" and zlib.crc32(name.encode()) % args.val_every == 0:
                split = "val"
            img = row["image"]
            data = img["bytes"] if isinstance(img, dict) else img
            if not data:
                counts["skipped"] += 1
                continue
            lines = []
            for ln in (row["label"] or "").splitlines():
                parts = ln.split()
                if len(parts) != 5:
                    continue
                cls = REMAP.get(int(float(parts[0])))
                if cls is None:
                    continue
                lines.append(" ".join([str(cls), *parts[1:]]))
            (out / "images" / split).mkdir(parents=True, exist_ok=True)
            (out / "labels" / split).mkdir(parents=True, exist_ok=True)
            (out / "images" / split / f"{name}.jpg").write_bytes(data)
            (out / "labels" / split / f"{name}.txt").write_text("\n".join(lines))
            counts[split] += 1
            counts["boxes"] += len(lines)
    print(counts)


if __name__ == "__main__":
    main()
