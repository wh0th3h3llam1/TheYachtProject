"""Command line: `python -m eris.cli <command>`.

  api        run the API (same as uvicorn eris.api:app)
  simulate   publish simulated Signal K deltas to a running API
  backfill   load a CSV of time,path,value into the database
  points     print the point registry
  vision     camera watch: `vision scan <video> --camera cam1 --model <weights>`
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json


def main() -> None:
    ap = argparse.ArgumentParser(prog="eris")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("api"); a.add_argument("--host", default="0.0.0.0"); a.add_argument("--port", type=int, default=8000)
    s = sub.add_parser("simulate")
    s.add_argument("--url", default="http://localhost:8000/api/ingest/signalk")
    s.add_argument("--scenario", default="cruise"); s.add_argument("--hz", type=float, default=1.0)
    s.add_argument("--token", default=None)
    b = sub.add_parser("backfill"); b.add_argument("csv"); b.add_argument("--source", default="backfill")
    sub.add_parser("points")
    v = sub.add_parser("vision").add_subparsers(dest="vcmd", required=True)
    vs = v.add_parser("scan", help="run a YOLO model over a video and write a detection track")
    vs.add_argument("video"); vs.add_argument("--camera", required=True)
    vs.add_argument("--model", required=True, help="YOLO weights (.pt or .onnx) trained on fire/smoke/...")
    vs.add_argument("--out", default=None, help="default: media/tracks/<camera>.json")
    vs.add_argument("--fps", type=float, default=8.0); vs.add_argument("--device", default=None)
    vs.add_argument("--conf", type=float, default=0.25); vs.add_argument("--confirm-conf", type=float, default=0.45)
    args = ap.parse_args()

    if args.cmd == "api":
        import uvicorn
        uvicorn.run("eris.api:app", host=args.host, port=args.port)
    elif args.cmd == "simulate":
        asyncio.run(_simulate(args))
    elif args.cmd == "backfill":
        asyncio.run(_backfill(args))
    elif args.cmd == "vision":
        _vision(args)
    elif args.cmd == "points":
        from . import registry
        for p in registry.load().values():
            print(f"{p.path:58} {p.unit or '-':8} {'candidate' if not p.sensed else ''}{'derived' if p.derived else ''}")


def _vision(args) -> None:
    import logging
    from pathlib import Path
    from .vision import cameras, detector
    logging.basicConfig(level=logging.INFO)
    cam = cameras.by_id(args.camera)
    out = Path(args.out) if args.out else cameras.MEDIA / "tracks" / f"{args.camera}.json"
    summary = detector.scan(Path(args.video), camera=args.camera, model_path=args.model, out=out,
                            sample_fps=args.fps, crop=cam.crop if cam else (0, 0, 1, 1), min_conf=args.conf,
                            confirm_conf=args.confirm_conf, device=args.device)
    print(json.dumps(summary, indent=2))


async def _simulate(args) -> None:
    import httpx
    from .sources.simulator import Simulator
    headers = {"X-Ingest-Token": args.token} if args.token else {}
    async with httpx.AsyncClient(timeout=10) as client:
        async def emit(delta):
            r = await client.post(args.url, json=delta, headers=headers)
            r.raise_for_status()
        await Simulator(emit, args.scenario, args.hz).run()


async def _backfill(args) -> None:
    """CSV columns: time (ISO 8601), path, value (wire units). Runs the full pipeline, rules included."""
    from . import db
    from .config import settings
    from .live import Hub
    from .pipeline import Pipeline
    from .store import Store
    pool = await db.open_pool(settings.database_url)
    info = await db.migrate(pool)
    pipe = Pipeline(Store(pool, info["timescaledb"]), Hub())
    n = 0
    with open(args.csv, newline="") as f:
        rows = csv.DictReader(f)
        group, cur_t = [], None
        for row in rows:
            if cur_t and row["time"] != cur_t:
                await _flush(pipe, cur_t, group, args.source); n += len(group); group = []
            cur_t = row["time"]
            group.append({"path": row["path"], "value": float(row["value"])})
        if group:
            await _flush(pipe, cur_t, group, args.source); n += len(group)
    await pipe.flush_baselines()
    await pool.close()
    print(json.dumps({"rows": n, **pipe.stats}))


async def _flush(pipe, t, values, source):
    await pipe.ingest_delta({"updates": [{"source": {"label": source}, "timestamp": t, "values": values}]})


if __name__ == "__main__":
    main()
