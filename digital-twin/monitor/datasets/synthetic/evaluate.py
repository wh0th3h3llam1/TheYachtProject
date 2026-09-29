"""Score vision.pipeline.analyze_video against the synthetic ground truth in labels.json.

    python evaluate.py              # all clips -> results.json + results.md
    python evaluate.py smoke_1 ...  # subset (by clip name)

Matching rules (per clip, per event_type):
  * a prediction matches a GT event of the same type if their frame intervals overlap at all;
  * one-to-one: a prediction matches at most one GT event and a GT event at most one prediction
    (required GT events are matched first, largest overlap wins);
  * extra predictions overlapping an already-matched GT event are counted as `duplicates`
    (fragmented alerts), not as false positives;
  * any other unmatched prediction is a false positive; an unmatched required GT event is a false negative;
  * an unmatched optional GT event is ignored; a matched optional one counts towards precision (it is a
    correct alert) but not towards recall (recall only covers required events).
Detection delay = (pred.start_frame - gt.start_frame) / fps over all matches (can be negative).
"""
from __future__ import annotations

import json
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT.parent.parent / "yacht-monitoring-prototype" / "backend"
EVENT_TYPES = ["smoke", "fire", "leak", "overheating", "abnormal_motion", "person"]


def load_pipeline():
    sys.path.insert(0, str(BACKEND))
    try:
        from vision.pipeline import analyze_video  # noqa: WPS433
    except Exception as exc:  # backend is built in parallel; fail soft
        print(f"[evaluate] vision.pipeline is not importable yet ({type(exc).__name__}: {exc}).\n"
              f"[evaluate] Nothing was scored. Re-run once {BACKEND / 'vision' / 'pipeline.py'} exists.")
        sys.exit(3)
    return analyze_video


def _ov(a, b):
    return min(a["end_frame"], b["end_frame"]) - max(a["start_frame"], b["start_frame"]) + 1


def match_clip(preds, gts, fps):
    out = {t: {"tp": 0, "tp_optional": 0, "fp": 0, "fn": 0, "duplicates": 0, "delays": []} for t in EVENT_TYPES}
    detail = []
    for et in sorted({e["event_type"] for e in preds} | {g["event_type"] for g in gts}):
        st = out.setdefault(et, {"tp": 0, "tp_optional": 0, "fp": 0, "fn": 0, "duplicates": 0, "delays": []})
        P = [p for p in preds if p["event_type"] == et]
        G = sorted([g for g in gts if g["event_type"] == et], key=lambda g: (g.get("optional", False), g["start_frame"]))
        used = set()
        for g in G:
            cands = [(i, _ov(p, g)) for i, p in enumerate(P) if i not in used and _ov(p, g) > 0]
            if cands:
                i, _ = max(cands, key=lambda c: (c[1], -P[c[0]]["start_frame"]))
                used.add(i)
                d = (P[i]["start_frame"] - g["start_frame"]) / fps
                st["delays"].append(d)
                st["tp_optional" if g.get("optional") else "tp"] += 1
                detail.append({"event_type": et, "gt": [g["start_frame"], g["end_frame"]], "optional": bool(g.get("optional")),
                               "pred": [P[i]["start_frame"], P[i]["end_frame"]], "delay_s": round(d, 3), "result": "hit"})
            elif not g.get("optional"):
                st["fn"] += 1
                detail.append({"event_type": et, "gt": [g["start_frame"], g["end_frame"]], "optional": False,
                               "pred": None, "result": "miss"})
            else:
                detail.append({"event_type": et, "gt": [g["start_frame"], g["end_frame"]], "optional": True,
                               "pred": None, "result": "optional_miss"})
        for i, p in enumerate(P):
            if i in used:
                continue
            if any(_ov(p, g) > 0 for g in G):
                st["duplicates"] += 1
                res = "duplicate"
            else:
                st["fp"] += 1
                res = "false_alarm"
            detail.append({"event_type": et, "gt": None, "pred": [p["start_frame"], p["end_frame"]], "result": res})
    return out, detail


def _ratio(a, b):
    return round(a / b, 4) if b else None


def finalize_type(st):
    tp_all = st["tp"] + st["tp_optional"]
    p = _ratio(tp_all, tp_all + st["fp"])
    r = _ratio(st["tp"], st["tp"] + st["fn"])
    f1 = round(2 * p * r / (p + r), 4) if p is not None and r is not None and (p + r) > 0 else None
    d = st.pop("delays")
    return {**st, "precision": p, "recall": r, "f1": f1,
            "mean_delay_s": round(statistics.mean(d), 3) if d else None,
            "median_delay_s": round(statistics.median(d), 3) if d else None}


def main():
    labels = json.loads((ROOT / "labels.json").read_text())
    fps = labels.get("fps", 15)
    wanted = set(sys.argv[1:])
    clips = [c for c in labels["clips"] if not wanted or Path(c["file"]).stem in wanted]
    analyze_video = load_pipeline()

    agg = {t: {"tp": 0, "tp_optional": 0, "fp": 0, "fn": 0, "duplicates": 0, "delays": []} for t in EVENT_TYPES}
    per_clip, tot_frames, tot_s, neg_preds, neg_min, errors = [], 0, 0.0, 0, 0.0, 0
    for c in clips:
        path = ROOT / c["file"]
        t0 = time.perf_counter()
        try:
            res = analyze_video(str(path), camera_id="synthetic_bench", kind=c.get("kind"), save_evidence=False)
        except Exception as exc:
            errors += 1
            print(f"{c['file']:32s} ERROR {type(exc).__name__}: {exc}")
            per_clip.append({"file": c["file"], "kind": c.get("kind"), "error": f"{type(exc).__name__}: {exc}",
                             "ground_truth": c["events"], "predicted": []})
            continue
        wall = time.perf_counter() - t0
        n = int(res.get("frames_processed") or c.get("n_frames") or 0)
        tot_frames += n
        tot_s += wall
        preds = [{"event_type": e["event_type"], "start_frame": int(e["start_frame"]), "end_frame": int(e["end_frame"]),
                  "confidence": e.get("confidence")} for e in res.get("events", [])]
        stats, detail = match_clip(preds, c["events"], fps)
        for et, st in stats.items():
            a = agg.setdefault(et, {"tp": 0, "tp_optional": 0, "fp": 0, "fn": 0, "duplicates": 0, "delays": []})
            for k in ("tp", "tp_optional", "fp", "fn", "duplicates"):
                a[k] += st[k]
            a["delays"] += st["delays"]
        negative = len(c["events"]) == 0
        if negative:
            neg_preds += len(preds)
            neg_min += n / fps / 60
        per_clip.append({
            "file": c["file"], "kind": c.get("kind"), "negative": negative, "frames": n,
            "analysis_fps": round(n / wall, 1) if wall else None,
            "ground_truth": c["events"], "predicted": preds, "matches": detail,
            "false_alarms": sum(1 for d in detail if d["result"] == "false_alarm"),
            "misses": sum(1 for d in detail if d["result"] == "miss"),
        })
        print(f"{c['file']:32s} {n:4d}f {n / wall:6.1f}fps  GT={[g['event_type'] for g in c['events'] if not g.get('optional')]} "
              f"PRED={[(p['event_type'], p['start_frame'], p['end_frame']) for p in preds]}")

    per_type = {et: finalize_type(st) for et, st in agg.items()}
    tp = sum(v["tp"] for v in per_type.values())
    tpo = sum(v["tp_optional"] for v in per_type.values())
    fp = sum(v["fp"] for v in per_type.values())
    fn = sum(v["fn"] for v in per_type.values())
    P, R = _ratio(tp + tpo, tp + tpo + fp), _ratio(tp, tp + fn)
    summary = {
        "clips_evaluated": len(clips) - errors, "clips_errored": errors,
        "negative_clips": sum(1 for c in per_clip if c.get("negative")),
        "total_frames": tot_frames, "total_analysis_s": round(tot_s, 2),
        "analysis_fps": round(tot_frames / tot_s, 1) if tot_s else None,
        "micro_precision": P, "micro_recall": R,
        "micro_f1": round(2 * P * R / (P + R), 4) if P and R else None,
        "tp": tp, "tp_optional": tpo, "fp": fp, "fn": fn,
        "duplicates": sum(v["duplicates"] for v in per_type.values()),
        "false_alarms_on_negative_clips": neg_preds,
        "negative_minutes": round(neg_min, 3),
        "false_alarms_per_minute_negative": round(neg_preds / neg_min, 3) if neg_min else None,
        "fps": fps,
    }
    out = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "dataset": "synthetic engine-room v1 (datasets/synthetic/labels.json)",
           "matching": "temporal overlap per event_type, one-to-one; optional GT not counted as FN",
           "summary": summary, "per_type": per_type, "per_clip": per_clip}
    (ROOT / "results.json").write_text(json.dumps(out, indent=2))
    write_md(out)
    print(json.dumps(summary, indent=2))


def _f(v):
    return "-" if v is None else (f"{v:.2f}" if isinstance(v, float) else str(v))


def write_md(out):
    s = out["summary"]
    L = ["# Synthetic benchmark results", "",
         f"Generated {out['generated_at']} by `datasets/synthetic/evaluate.py` against `vision.pipeline.analyze_video`.",
         "Synthetic clips only: these numbers check that the detectors respond to the intended cues and do not respond "
         "to the hard negatives. They are not field accuracy.", "",
         "## Summary", "",
         "| metric | value |", "|---|---|"]
    for k in ("clips_evaluated", "clips_errored", "micro_precision", "micro_recall", "micro_f1", "tp", "tp_optional",
              "fp", "fn", "duplicates", "false_alarms_on_negative_clips", "negative_minutes",
              "false_alarms_per_minute_negative", "total_frames", "analysis_fps"):
        L.append(f"| {k} | {_f(s.get(k))} |")
    L += ["", "## Per event type", "",
          "| type | TP | TP (optional) | FP | FN | dup | precision | recall | F1 | mean delay s | median delay s |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
    for et, v in out["per_type"].items():
        L.append(f"| {et} | {v['tp']} | {v['tp_optional']} | {v['fp']} | {v['fn']} | {v['duplicates']} | {_f(v['precision'])} "
                 f"| {_f(v['recall'])} | {_f(v['f1'])} | {_f(v['mean_delay_s'])} | {_f(v['median_delay_s'])} |")
    L += ["", "## Per clip", "", "| clip | ground truth | predicted | false alarms | misses | fps |", "|---|---|---|---|---|---|"]
    for c in out["per_clip"]:
        gt = ", ".join(f"{g['event_type']}{'?' if g.get('optional') else ''} {g['start_frame']}-{g['end_frame']}"
                       for g in c["ground_truth"]) or "(none)"
        if c.get("error"):
            L.append(f"| {Path(c['file']).stem} | {gt} | ERROR: {c['error']} | - | - | - |")
            continue
        pr = ", ".join(f"{p['event_type']} {p['start_frame']}-{p['end_frame']}" for p in c["predicted"]) or "(none)"
        L.append(f"| {Path(c['file']).stem} | {gt} | {pr} | {c['false_alarms']} | {c['misses']} | {_f(c['analysis_fps'])} |")
    L += ["", "`?` marks optional ground truth (not counted as a miss if undetected). Frame ranges are inclusive, 15 fps.",
          "Duplicates are extra predictions overlapping an already matched event (fragmented alerts); they are not "
          "counted as false positives."]
    (ROOT / "results.md").write_text("\n".join(L) + "\n")


if __name__ == "__main__":
    main()
