"""Set a detector's alarm threshold on one set of video clips and report it on a different set.

The 138 benchmark clips are split once into a calibration third and a test two-thirds, stratified by source and
label, by a hash of each clip's path (no result is involved). The split is written to ml/evaluation/video_split.json the
first time and only read after that, so every model is calibrated and tested on the same clips.

For one detector, the per-frame measurements cached by
    python ml/evaluation/video_benchmark.py --detector NAME --save-measurements
are replayed through the real event processor (model only, as on real feeds) for every pair of fire and smoke
thresholds on a grid. The rule, fixed before any v3 result exists:

    on the calibration clips, take the thresholds with the highest recall whose false-alarm clips do not exceed
    the reference model's false-alarm clips at the default policy; ties go to the higher thresholds.

Then the chosen thresholds, the default ones and the reference model are all scored on the test clips.

usage: python ml/evaluation/calibrate_threshold.py --detector fs-v2-indoor [--reference fs-v1-dfire]
writes ml/evaluation/calibration_<detector>.json
"""
from __future__ import annotations

import argparse
import copy
import gzip
import hashlib
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend" / "src"))
sys.path.insert(0, str(ROOT / "ml" / "evaluation"))

from video_benchmark import POSITIVE, replay  # noqa: E402
from eris_monitor.alerts import load_alarm_policy  # noqa: E402
from eris_monitor.perception import AnalyzerConfig  # noqa: E402

SPLIT = ROOT / "ml" / "evaluation" / "video_split.json"
GRID = [round(0.30 + 0.05 * i, 2) for i in range(11)]          # 0.30 .. 0.80


def make_split() -> dict:
    if SPLIT.exists():
        return json.loads(SPLIT.read_text())
    catalog = json.loads((ROOT / "data" / "video" / "catalog.json").read_text())["clips"]
    clips = [c for c in catalog if c["label"] in ("fire", "smoke", "negative", "engine_room", "shipboard_fire")
             and not c.get("cctv")]
    strata = defaultdict(list)
    for c in clips:
        strata[(c["source"], c["label"])].append(c["path"])
    calib, test = [], []
    for key in sorted(strata):
        paths = sorted(strata[key], key=lambda p: hashlib.sha1(p.encode()).hexdigest())
        for i, p in enumerate(paths):
            (calib if i % 3 == 0 else test).append(p)
    split = {"made_by": "ml/evaluation/calibrate_threshold.py", "rule": "per (source, label), clips ordered by sha1(path); "
             "every third (index 0, 3, 6, ...) is calibration, the rest test", "calibration": sorted(calib),
             "test": sorted(test)}
    SPLIT.write_text(json.dumps(split, indent=1))
    return split


def load_cache(name: str) -> dict[str, dict]:
    p = ROOT / "ml" / "evaluation" / "cache" / f"measurements_{name}.jsonl.gz"
    if not p.exists():
        sys.exit(f"{p} missing: run  python ml/evaluation/video_benchmark.py --detector {name} --save-measurements")
    with gzip.open(p, "rt", encoding="utf-8") as f:
        return {r["path"]: r for r in map(json.loads, f)}


def policy_with(base: dict, t_fire: float | None, t_smoke: float | None) -> dict:
    pol = copy.deepcopy(base)
    hz = pol["confirmation"]["hazards"]
    for name, t in (("fire", t_fire), ("smoke", t_smoke)):
        if t is not None:
            hz[name]["on_thr"] = t
            hz[name]["off_thr"] = min(hz[name]["off_thr"], round(t - 0.05, 2))
    return pol


def score(cache: dict, paths: list[str], pol: dict, cfg: AnalyzerConfig) -> dict:
    pos = neg = hit = fa = 0
    lat = []
    for p in paths:
        r = cache[p]
        out = replay(r["measurements"], "yolo", pol, cfg)
        alarm = out["events"] > 0
        if r["label"] in POSITIVE:
            pos += 1
            hit += alarm
            if alarm:
                lat.append(out["first_s"])
        else:
            neg += 1
            fa += alarm
    lat.sort()
    return {"positive_clips": pos, "detected": hit, "recall": round(hit / max(1, pos), 3), "negative_clips": neg,
            "false_alarm_clips": fa, "median_time_to_alarm_s": lat[len(lat) // 2] if lat else None}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--detector", required=True)
    ap.add_argument("--reference", default="fs-v1-dfire", help="the model that is live now (scored at the default policy)")
    a = ap.parse_args()
    split = make_split()
    base, cfg = load_alarm_policy(), AnalyzerConfig()
    cache, ref = load_cache(a.detector), load_cache(a.reference)
    missing = [p for p in split["calibration"] + split["test"] if p not in cache or p not in ref]
    if missing:
        sys.exit(f"{len(missing)} split clips are not in the caches, e.g. {missing[0]}")

    ref_cal = score(ref, split["calibration"], base, cfg)
    budget = ref_cal["false_alarm_clips"]
    grid = []
    for tf in GRID:
        for ts in GRID:
            s = score(cache, split["calibration"], policy_with(base, tf, ts), cfg)
            grid.append({"fire": tf, "smoke": ts, **s})
            print(f"fire {tf:.2f} smoke {ts:.2f}: recall {s['recall']:.3f} false alarms {s['false_alarm_clips']}", flush=True)
    ok = [g for g in grid if g["false_alarm_clips"] <= budget]
    best = max(ok, key=lambda g: (g["recall"], g["fire"] + g["smoke"])) if ok else None

    test = {"reference_default": score(ref, split["test"], base, cfg),
            "detector_default": score(cache, split["test"], base, cfg)}
    if best:
        test["detector_calibrated"] = score(cache, split["test"], policy_with(base, best["fire"], best["smoke"]), cfg)
    d = test.get("detector_calibrated")
    r = test["reference_default"]
    out = {"detector": a.detector, "reference": a.reference, "split_file": "ml/evaluation/video_split.json",
           "calibration_clips": len(split["calibration"]), "test_clips": len(split["test"]),
           "rule": "highest calibration recall with false-alarm clips <= reference at default policy; ties to higher thresholds",
           "default_thresholds": {"fire": base["confirmation"]["hazards"]["fire"]["on_thr"],
                                  "smoke": base["confirmation"]["hazards"]["smoke"]["on_thr"]},
           "calibration": {"reference_default": ref_cal, "false_alarm_budget": budget,
                           "detector_default": score(cache, split["calibration"], base, cfg), "chosen": best},
           "test": test,
           "video_check_passed": bool(d and d["recall"] >= r["recall"] and d["false_alarm_clips"] <= r["false_alarm_clips"]),
           "video_check": "calibrated detector on the test clips: recall >= reference AND false-alarm clips <= reference",
           "grid": grid}
    results = ROOT / "ml" / "evaluation" / "local-results"
    results.mkdir(exist_ok=True)
    (results / f"calibration_{a.detector}.json").write_text(json.dumps(out, indent=1))
    print(json.dumps({k: out[k] for k in ("calibration", "test", "video_check_passed")}, indent=1))


if __name__ == "__main__":
    main()
