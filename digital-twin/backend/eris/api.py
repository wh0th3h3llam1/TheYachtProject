"""HTTP + WebSocket API. The dashboard is just a client of this."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import anthropic
from typing import Any

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import db, registry
from .ai.assistant import Assistant
from .config import settings
from .live import Hub
from .pipeline import Pipeline
from .sources import signalk_client
from .sources.simulator import SCENARIOS, Simulator
from .store import Store
from .units import to_display
from .vision import CLASSES, cameras as vision_cameras
from .vision.service import VisionService

log = logging.getLogger("eris.api")
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))


class App:
    store: Store
    pipeline: Pipeline
    hub: Hub
    ai: Assistant
    sim: Simulator | None = None
    vision: VisionService
    info: dict = {}


S = App()


def _jsonable(o):
    return json.loads(json.dumps(o, default=lambda x: x.isoformat() if isinstance(x, datetime) else str(x)))


def display_snapshot(values: dict[str, float], times: dict | None = None) -> dict:
    reg = registry.load()
    out = {}
    for path, v in values.items():
        unit = reg[path].unit if path in reg else None
        du, dv = to_display(unit, v)
        out[path] = {"v": None if dv is None else round(dv, 4), "u": du}
        if times and path in times:
            out[path]["t"] = times[path].isoformat() if hasattr(times[path], "isoformat") else times[path]
    return out


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    pool = await db.open_pool(settings.database_url)
    S.info = await db.migrate(pool)
    S.hub = Hub()
    S.store = Store(pool, has_rollup=S.info["timescaledb"])
    S.ai = Assistant(S.store, settings.anthropic_model, settings.ai_enabled)

    async def on_alarm(ev: dict):
        text = await S.ai.explain_event(ev)
        if text:
            await S.hub.publish({"type": "event.explained", "id": ev["id"], "explanation": text})

    S.pipeline = Pipeline(S.store, S.hub, on_alarm=on_alarm if S.ai.enabled else None)
    S.vision = VisionService(S.store, S.hub,
                             on_alarm=(lambda ev: asyncio.create_task(on_alarm(ev))) if S.ai.enabled else None)
    await S.pipeline.warm_start()
    stop = asyncio.Event()
    tasks = [asyncio.create_task(_flush_loop(stop)), asyncio.create_task(_live_loop(stop))]
    if os.environ.get("SIMULATE", "").lower() in ("1", "true", "yes", "on"):
        S.sim = Simulator(S.pipeline.ingest_delta, os.environ.get("SIM_SCENARIO", "cruise"))
        tasks.append(asyncio.create_task(S.sim.run(stop)))
        log.info("built-in simulator running (%s)", S.sim.scenario)
    if settings.signalk_url:
        tasks.append(asyncio.create_task(signalk_client.follow(settings.signalk_url, S.pipeline.ingest_delta, stop)))
    if (every := float(os.environ.get("REPORT_EVERY_H", "0") or 0)) > 0:
        tasks.append(asyncio.create_task(_report_loop(stop, every)))
    log.info("eris twin up: %s, AI %s", S.info, "on" if S.ai.enabled else S.ai.reason_off)
    yield
    stop.set()
    for t in tasks:
        t.cancel()
    await S.pipeline.flush_baselines()
    await pool.close()


async def _flush_loop(stop):
    while not stop.is_set():
        await asyncio.sleep(30)
        with contextlib.suppress(Exception):
            await S.pipeline.flush_baselines()


async def _live_loop(stop):
    while not stop.is_set():
        await asyncio.sleep(settings.live_interval_s)
        if S.hub.clients:
            await S.hub.publish({"type": "snapshot", "time": datetime.now(timezone.utc).isoformat(),
                                 "values": display_snapshot(S.pipeline.state),
                                 "scenario": S.sim.scenario if S.sim else None})


async def _report_loop(stop, every_h):
    while not stop.is_set():
        await asyncio.sleep(every_h * 3600)
        with contextlib.suppress(Exception):
            await S.ai.watch_report(every_h)


app = FastAPI(title="Eris twin API", version="0.1.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in settings.cors_origins.split(",")],
                   allow_methods=["*"], allow_headers=["*"])


def check_ingest_token(x_ingest_token: str | None = Header(default=None)):
    if settings.ingest_token and x_ingest_token != settings.ingest_token:
        raise HTTPException(401, "Missing or wrong X-Ingest-Token")


# ---------------------------------------------------------------- status
@app.get("/api/health")
async def health():
    return _jsonable({"ok": True, "db": S.info, "ai": S.ai.enabled, "ai_note": S.ai.reason_off,
                      "simulator": S.sim.scenario if S.sim else None,
                      "signalk": bool(settings.signalk_url), "pipeline": S.pipeline.stats,
                      "counts": await S.store.counts()})


@app.get("/api/points")
async def points(prefix: str | None = None):
    return _jsonable(await S.store.points(prefix))


@app.get("/api/live")
async def live(prefix: str | None = None):
    vals = {k: v for k, v in S.pipeline.state.items() if not prefix or k.startswith(prefix)}
    return _jsonable({"time": datetime.now(timezone.utc), "values": display_snapshot(vals, S.pipeline.state_time)})


@app.get("/api/history")
async def history(paths: str = Query(..., description="comma-separated paths"),
                  hours: float = Query(1, gt=0, le=24 * 365), bucket_s: int | None = Query(None, ge=1)):
    plist = [p for p in paths.split(",") if p][:16]
    end = datetime.now(timezone.utc)
    rows = await S.store.history(plist, end - timedelta(hours=hours), end, bucket_s)
    reg = registry.load()
    out = {}
    for p, series in rows.items():
        u = reg[p].unit if p in reg else None
        out[p] = {"unit": to_display(u, 0)[0] if u else u,
                  "points": [{"t": r["t"], "avg": to_display(u, r["avg"])[1],
                              "min": to_display(u, r["min"])[1], "max": to_display(u, r["max"])[1]} for r in series]}
    return _jsonable(out)


@app.get("/api/stats")
async def stats(path: str, hours: float = 24):
    return _jsonable(await S.ai.tools.t_get_stats(path, hours))


@app.get("/api/events")
async def events(open: bool = False, hours: float | None = None, limit: int = 100, severity: str | None = None):
    since = datetime.now(timezone.utc) - timedelta(hours=hours) if hours else None
    return _jsonable(await S.store.events(open_only=open, since=since, limit=limit, severity=severity))


@app.post("/api/events/{event_id}/ack")
async def ack(event_id: int):
    if not await S.store.ack_event(event_id):
        raise HTTPException(404, "No such unacknowledged event")
    return {"ok": True}


@app.post("/api/events/{event_id}/explain")
async def explain(event_id: int):
    ev = await S.store.event(event_id)
    if not ev:
        raise HTTPException(404, "No such event")
    if not S.ai.enabled:
        raise HTTPException(503, S.ai.reason_off)
    try:
        return {"explanation": await S.ai.explain_event(ev)}
    except anthropic.APIError as e:
        raise HTTPException(502, f"AI request failed: {e.__class__.__name__}")


@app.get("/api/quarantine")
async def quarantine():
    return _jsonable(await S.store.quarantined())


# ---------------------------------------------------------------- ingest
@app.post("/api/ingest/signalk", dependencies=[Depends(check_ingest_token)])
async def ingest(body: Any = Body(...)):
    deltas = body if isinstance(body, list) else [body]
    totals = {"accepted": 0, "rejected": 0, "derived": 0, "events": 0}
    for d in deltas[:500]:
        r = await S.pipeline.ingest_delta(d)
        for k in totals:
            totals[k] += r[k]
    return totals


@app.websocket("/api/ingest/ws")
async def ingest_ws(ws: WebSocket, token: str | None = None):
    if settings.ingest_token and token != settings.ingest_token:
        await ws.close(code=4401)
        return
    await ws.accept()
    try:
        while True:
            await S.pipeline.ingest_delta(json.loads(await ws.receive_text()))
    except WebSocketDisconnect:
        pass


# ---------------------------------------------------------------- live stream
@app.websocket("/api/live/ws")
async def live_ws(ws: WebSocket):
    await ws.accept()
    q = S.hub.subscribe()
    try:
        await ws.send_json(_jsonable({"type": "snapshot", "values": display_snapshot(S.pipeline.state),
                                      "scenario": S.sim.scenario if S.sim else None,
                                      "events": await S.store.events(limit=30)}))
        while True:
            await ws.send_json(_jsonable(await q.get()))
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        S.hub.unsubscribe(q)


# ---------------------------------------------------------------- AI
class AskBody(BaseModel):
    question: str = Field(min_length=2, max_length=2000)
    history: list[dict] = Field(default_factory=list, max_length=20)


@app.post("/api/ask")
async def ask(body: AskBody):
    history = [{"role": m["role"], "content": str(m["content"])[:4000]} for m in body.history
               if m.get("role") in ("user", "assistant") and m.get("content")]
    try:
        res = await S.ai.ask(body.question, history)
    except anthropic.AuthenticationError:
        raise HTTPException(503, "AI is off: the Anthropic credentials were rejected.")
    except anthropic.RateLimitError:
        raise HTTPException(429, "AI is rate limited; try again in a minute.")
    except anthropic.APIError as e:
        raise HTTPException(502, f"AI request failed: {e.__class__.__name__}")
    if res.get("ai"):
        await S.store.add_insight("answer", body.question[:200], res["answer"], {"trace": res["trace"]})
    return _jsonable(res)


@app.post("/api/reports/watch")
async def watch_report(hours: float = Query(24, gt=0, le=24 * 31)):
    try:
        return _jsonable(await S.ai.watch_report(hours))
    except anthropic.APIError as e:
        raise HTTPException(502, f"AI request failed: {e.__class__.__name__}")


@app.get("/api/insights")
async def insights(kind: str | None = None, limit: int = 20):
    return _jsonable(await S.store.insights(kind, limit))


# ---------------------------------------------------------------- simulator control
class ScenarioBody(BaseModel):
    name: str


@app.post("/api/sim/scenario")
async def set_scenario(body: ScenarioBody):
    if not S.sim:
        raise HTTPException(409, "The built-in simulator is not running (set SIMULATE=1).")
    try:
        S.sim.set_scenario(body.name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"scenario": S.sim.scenario, "available": list(SCENARIOS)}


# ---------------------------------------------------------------- camera watch
@app.get("/api/vision/cameras")
async def vision_camera_list():
    return [c.public() for c in vision_cameras.load()]


class DetectionBody(BaseModel):
    camera: str = Field(min_length=1, max_length=40)
    cls: str
    conf: float = Field(ge=0, le=1)
    box: list[float] = Field(min_length=4, max_length=4)
    source: str = Field(pattern="^(model|simulated)$")
    video_t: float | None = None
    model: str | None = Field(default=None, max_length=120)


@app.post("/api/vision/detections")
async def vision_detection(body: DetectionBody):
    """A confirmed detection: from the detector, from replaying a recorded track, or from a Simulate button."""
    if body.cls not in CLASSES:
        raise HTTPException(400, f"cls must be one of {', '.join(CLASSES)}")
    if not vision_cameras.by_id(body.camera):
        raise HTTPException(404, "No such camera")
    return _jsonable(await S.vision.record(**body.model_dump()))


@app.post("/api/vision/resolve")
async def vision_resolve(camera: str | None = None):
    return {"cleared": await S.vision.resolve(camera)}


@app.get("/api/vision/detections")
async def vision_recent(limit: int = 50):
    return _jsonable(await S.vision.recent(limit))


# ---------------------------------------------------------------- the dashboard
SITE = Path(os.environ.get("SITE_DIR", Path(__file__).resolve().parents[2]))
if vision_cameras.MEDIA.exists():
    app.mount("/media", StaticFiles(directory=vision_cameras.MEDIA), name="media")
if (SITE / "web" / "dist" / "index.html").exists():
    app.mount("/app", StaticFiles(directory=SITE / "web" / "dist", html=True), name="app")
if (SITE / "twin" / "index.html").exists():
    app.mount("/", StaticFiles(directory=SITE, html=True), name="site")
