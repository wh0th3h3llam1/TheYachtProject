"""HTTP API and the screens.

Pages: ``/`` is the control-room screen (``frontend/panel.html``, with its own files under ``/panel/`` and the
vendored three.js and fonts under ``/vendor/``) and ``/console`` the earlier console. The presentation page
about the project loads its fonts and scripts from the internet, so this server does not serve it.

Every data route is served under ``/api``. Reads are open on the local network; anything that
changes state (acknowledge, resolve, approve, demo controls) needs an operator id and PIN,
checked against the salted PBKDF2 hashes in the operator table. ``/api/stream`` is a
server-sent-event feed of alerts, decisions, actuator commands and camera health, so the
screens update without polling. ``/api/incidents`` is what the control-room screen shows: the open
alerts grouped by space. The shapes are written down in ``docs/api/API_PANEL.md``.
"""
from __future__ import annotations

import asyncio
import logging
import json
import mimetypes
import secrets
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from starlette.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ..alerts.service import AlertError
from ..db.models import Audit
from ..footage import FootageCatalogue
from ..governor.service import GovernorError
from ..util import iso, new_id, r3

log = logging.getLogger(__name__)

# Windows takes MIME types from the registry, where .js is often text/plain: a browser then refuses to run an
# ES module. Fix the types this server hands out.
for _ext, _type in ((".js", "text/javascript"), (".mjs", "text/javascript"), (".css", "text/css"),
                    (".woff2", "font/woff2"), (".json", "application/json"), (".svg", "image/svg+xml")):
    mimetypes.add_type(_type, _ext)


class Static(StaticFiles):
    """Files of one folder and nothing outside it, each sent with the given Cache-Control."""

    def __init__(self, directory: Path, cache_control: str, *, html: bool = False) -> None:
        super().__init__(directory=str(directory), check_dir=False, html=html)
        self.cache_control = cache_control

    def lookup_path(self, path: str):
        try:
            return super().lookup_path(path)
        except ValueError:          # another drive letter on Windows: not ours
            return "", None

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = self.cache_control
        return response


STREAM_TOPICS = ("alerts/#", "governor/#", "actuators/#", "events/#", "evidence/#", "explanations/#", "health/camera/#")
SCENARIOS = {
    "smoke": "Smoke rises in the engine room (camera); the air temperature follows",
    "fire": "A flame by the main engine (camera), heat and smoke on the sensors",
    "hot_work": "Real footage of hot work (steel cutting in a shipyard, US Navy) on the forward camera, with a welding permit open: a flame, but no fire alarm",
    "leak": "Real footage of a flooding drill (US Navy damage-control trainer) on the forward camera, and the bilge rising",
    "overheat": "A blocked sea-water strainer: early warning, then an alarm limit",
    "camera_cut": "The forward camera's cable is cut",
    "gateway_down": "The telemetry gateway goes silent (cameras keep working)",
    "loose_object": "Something rolling about in the generator room",
    "real_yacht_fire": "Real marina CCTV (NTSB docket DCA25FM046, 2025): smoke, then a yacht fire at the berth, on the berth camera",
    "real_engine_fire": "Real engine-room CCTV: the President Eisenhower fire (2021), main engine room camera, on the forward camera",
    "real_ship_fire": "Real engine-room CCTV: the President Eisenhower fire (2021), aux boiler camera, on the forward camera",
    "real_smoke": "Real footage: indoor smoke (KMU fire and smoke database) on the forward camera",
    "real_fire": "Real footage: indoor heptane fire (KMU) on the forward camera",
    "real_false_alarm": "Real footage: fire-coloured objects that are not fire (KMU) on the forward camera",
    "reset": "End the demo: calm camera pictures back, engine model back to normal, demo alarms closed",
}
# Plain titles for the screen and the presenter.
SCENARIO_TITLES = {
    "smoke": "Smoke in the engine room (computer-drawn)",
    "fire": "Fire in the engine room (computer-drawn)",
    "hot_work": "Hot work with a permit open (shipyard recording)",
    "leak": "Water coming in, bilge rising (flooding-drill recording)",
    "overheat": "Blocked sea-water strainer (simulated engine)",
    "camera_cut": "Forward camera cable cut",
    "gateway_down": "Engine sensors stop reporting",
    "loose_object": "Loose object in the generator room (computer-drawn)",
    "real_yacht_fire": "Recording: yacht fire at a marina berth (NTSB, 2025)",
    "real_engine_fire": "Recording: ship engine-room fire (President Eisenhower, 2021)",
    "real_ship_fire": "Recording: ship boiler-flat fire (President Eisenhower, 2021)",
    "real_smoke": "Recording: indoor smoke (test footage)",
    "real_fire": "Recording: indoor fuel fire (test footage)",
    "real_false_alarm": "Recording: fire-coloured objects, no fire",
    "reset": "End the demo and reset",
}
# Recordings a scenario plays once on a camera; the camera then returns to its vessel.yaml source.
SCENARIO_CLIPS = {
    "real_yacht_fire": ("cam-berth-1", "data/cctv/ntsb_sunny_isles_marina_yacht_fire.mp4"),
    "real_engine_fire": ("cam-er-1", "data/cctv/eisenhower_main_engine.mp4"),
    "real_ship_fire": ("cam-er-1", "data/cctv/eisenhower_aux_boiler.mp4"),
    "real_smoke": ("cam-er-1", "data/video/clips/kmu_fire_smoke__indoor_daytime_smoke.mp4"),
    "real_fire": ("cam-er-1", "data/video/clips/kmu_fire_smoke__indoor_night_20m_heptane_001.mp4"),
    "real_false_alarm": ("cam-er-1", "data/video/clips/kmu_fire_smoke__like_object_01.mp4"),
}
# Recordings a scenario loops until the demo is reset, because the situation they show lasts (water keeps coming
# in, the welder keeps working). Both are fixed-camera stretches of US Navy public-domain video (data/cctv/README.md).
SCENARIO_LOOPS = {
    "leak": ("cam-er-1", "data/cctv/navy_wet_trainer_flooding.mp4", "Flooding drill, US Navy damage-control trainer"),
    "hot_work": ("cam-er-1", "data/cctv/shipyard_hot_work.mp4", "Hot work in a shipyard, US Navy"),
}
# What the engine-room sensors would read while a recording plays on the forward camera: (fault, space, size,
# seconds into the clip when it starts). The readings are simulated; they start when the flames or smoke do.
# The false-alarm clip has none: nothing is burning, so the readings stay normal.
SCENARIO_READINGS = {
    "real_engine_fire": ("fire", "engine_room", 1.0, 8.0),    # first flash about 8 s in (data/cctv/README.md)
    "real_ship_fire": ("fire", "engine_room", 1.0, 8.0),
    "real_fire": ("fire", "engine_room", 1.0, 3.0),
    "real_smoke": ("smoke", "engine_room", 0.5, 3.0),
}
OVERHEAT_HOT_SPOT_DELAY_FRAMES = 450
# The order a presenter runs them in. ``say`` is one sentence to say; ``expect`` is what the code then does.
DEMO_SCRIPT = [
    {"scenario": None, "title": "Start: everything normal",
     "say": "This is the control-room screen with nothing wrong: the engine readings come from a simulated engine "
            "and the cameras show calm recordings looped as live; the footer and each tile's hover text say so.",
     "expect": "State NORMAL and no incidents. The forward camera plays a recording of a superyacht engine room in "
               "normal running, the berth camera a normal night at a marina, the generator-room camera public-domain "
               "footage of diesel sets, and the thermal camera a thermal picture made from a real frame of the engine room. Alarms left open by an earlier run were closed when the server started."},
    {"scenario": "overheat", "title": SCENARIO_TITLES["overheat"],
     "say": "The sea-water strainer is slowly blocking; the system notices the readings leaving their normal "
            "pattern before any alarm limit is reached.",
     "expect": "After about 15 to 30 seconds a CAUTION incident, \"Unusual reading in the engine room\", from the "
               "engine sensors: sea-water flow first, and oil pressure, coolant, exhaust or oil temperature can "
               "join. 45 seconds after the start a drawn hot spot begins to grow on the right-hand engine in the thermal picture; some "
               "seconds later the incident becomes an ALARM, \"Hot spot in the engine room\", led by the thermal "
               "camera. After about a minute and a half the sea-water flow falls below its alarm limit and shows as "
               "a second ALARM signal. Whether the coolant temperature also passes its own limit depends on the "
               "engine load at the time. Source: simulated."},
    {"scenario": "reset", "title": "Reset before the camera cases",
     "say": "I reset the demo so the next case starts from normal.",
     "expect": "Cameras on their default pictures, drawn effects and engine faults cleared, the engine model back "
               "at steady normal readings, and every open demo alarm closed as a test by system:reset. State "
               "NORMAL."},
    {"scenario": "leak", "title": SCENARIO_TITLES["leak"],
     "say": "Water is coming in: the bilge sensor sees the level rise, and the forward camera shows real footage of "
            "a flooding drill.",
     "expect": "The forward camera loops a fixed overhead shot of a US Navy damage-control trainer being flooded "
               "(public domain; the tile's hover text names it). The simulated bilge level climbs from about 4 cm "
               "by roughly 1 cm every 5 seconds; within about 10 seconds it shows as unusual and a CAUTION "
               "incident opens in the engine room, led by the bilge level alone; after about 75 seconds it reaches "
               "the 15 cm alarm limit and the incident becomes an ALARM, \"High bilge level in the engine room\". The camera raises nothing: the detector "
               "has no flooding class for real footage. The footage loops until reset."},
    {"scenario": "reset", "title": "Reset before the welding case",
     "say": "Reset again.",
     "expect": "The forward camera returns to its calm recording, the engine model to normal readings, and the "
               "alarms are closed as tests. State NORMAL."},
    {"scenario": "hot_work", "title": SCENARIO_TITLES["hot_work"],
     "say": "Hot work with a permit open: there is a real torch and real sparks in the picture, and no fire alarm.",
     "expect": "The scenario first opens a 10-minute welding permit for the engine room (listed by /api/hot-work, "
               "opened by \"demo scenario\"), then loops real US Navy footage of steel cutting in a shipyard on the "
               "forward camera. While the permit is open, a small flame right next to a person is not counted "
               "towards a fire. Without an open permit the same picture raises a fire alarm, and so does this one "
               "once the permit runs out or is ended; a flame that grows past torch size, or any smoke, alarms "
               "even with the permit."},
    {"scenario": "reset", "title": "Reset before the recordings",
     "say": "Reset again.",
     "expect": "The permit is ended and the forward camera returns to its calm recording. State NORMAL."},
    {"scenario": "real_engine_fire", "title": SCENARIO_TITLES["real_engine_fire"],
     "say": "This is real CCTV from the engine room of the container ship President Eisenhower in 2021, played "
            "through the same detector; the screen labels it as a recording, not this boat.",
     "expect": "The forward camera plays the recording once (about one minute). About 10 seconds in, an ALARM "
               "incident \"Fire in the engine room\" from the forward camera, with source kind \"recording\" and "
               "the clip's title. When the clip ends the camera returns to its calm default recording; the alarm "
               "stays open until someone acknowledges and closes it, or until reset. The engine sensors stay "
               "normal, because only the picture is a recording."},
    {"scenario": "reset", "title": "Reset before the false-alarm clip",
     "say": "Reset once more, so the next clip is judged on a quiet screen.",
     "expect": "The fire alarm from the recording is closed as a test. State NORMAL."},
    {"scenario": "real_false_alarm", "title": SCENARIO_TITLES["real_false_alarm"],
     "say": "And this is real footage of fire-coloured objects that are not fire: the screen stays quiet.",
     "expect": "The forward camera plays the clip once (about 7 seconds) and returns to its default picture. No "
               "incident is raised. If one ever is, it is a false alarm and is labelled as coming from a "
               "recording."},
    {"scenario": "reset", "title": SCENARIO_TITLES["reset"],
     "say": "Reset: the screen is back to normal and ready for questions.",
     "expect": "Every camera on its default picture, the engine model at normal readings, all demo alarms closed "
               "as tests. State NORMAL."},
]


class AskBody(BaseModel):
    """``POST /api/ask``: one question, 1 to 500 characters. A longer one is refused with 422."""
    question: str = Field(min_length=1, max_length=500)


def create_app(rt, *, project: bool = False, platform: FastAPI | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app):
        if platform is None:
            yield
        else:
            async with platform.router.lifespan_context(platform):
                yield

    app = FastAPI(title="The Yacht Project", version="1.0.0", docs_url="/api/docs",
                  openapi_url="/api/openapi.json", lifespan=lifespan)
    if platform is not None:
        app.mount("/eris", platform, name="eris-platform")

    web = rt.settings.root / "frontend"
    catalogue = FootageCatalogue(rt.settings.root)

    # ---- operators: PIN once for a session token; lockout after repeated failures --------------
    sessions: dict[str, dict[str, Any]] = {}      # token -> {"op", "last"}
    failures: dict[str, list[float]] = {}         # operator or client address -> recent failure times
    # Per operator: 5 wrong PINs lock that operator. Per console address the limit is higher (20), so one crew
    # member mistyping on the shared bridge tablet cannot lock the captain out during an alarm.
    IDLE_S, MAX_FAIL, MAX_FAIL_IP, WINDOW_S, LOCK_S = 15 * 60, 5, 20, 300, 300
    lock = threading.Lock()

    def _audit(actor: str, verb: str, detail: dict) -> None:
        try:
            with rt.db.write() as s:
                s.add(Audit(ts=time.time(), actor=actor, verb=verb, target="console", detail=detail))
        except Exception:  # noqa: BLE001 - auditing must never block an operator
            pass

    def _locked(keys: list[str]) -> float:
        t = time.time()
        with lock:
            for k in keys:
                recent = [x for x in failures.get(k, []) if t - x < WINDOW_S]
                failures[k] = recent
                if len(recent) >= (MAX_FAIL_IP if k.startswith("ip:") else MAX_FAIL):
                    return max(0.0, recent[-1] + LOCK_S - t)
        return 0.0

    def check_operator(op: str, pin: str, client: str) -> str:
        keys = [f"op:{op}", f"ip:{client}"]
        wait = _locked(keys)
        if wait:
            raise HTTPException(429, f"Too many wrong PINs. Try again in {int(wait // 60) + 1} min.")
        if not rt.registry.check_pin(op, pin):
            with lock:
                for k in keys:
                    failures.setdefault(k, []).append(time.time())
            _audit(op or "?", "login_failed", {"client": client})
            raise HTTPException(401, "operator id or PIN not accepted")
        with lock:
            for k in keys:
                failures.pop(k, None)
        return op

    def operator(body: dict[str, Any], request: Request | None = None) -> str:
        token = str(body.get("token") or "")
        if request is not None and not token:
            h = request.headers.get("authorization", "")
            token = h[7:] if h.lower().startswith("bearer ") else ""
        if token:
            with lock:
                s = sessions.get(token)
                if s and time.time() - s["last"] < IDLE_S:
                    s["last"] = time.time()
                    return s["op"]
                sessions.pop(token, None)
            raise HTTPException(401, "session expired: sign in again")
        op, pin = str(body.get("operator") or ""), str(body.get("pin") or "")
        if not rt.settings.auth_required:
            return op or "console"
        client = request.client.host if request is not None and request.client else "?"
        return check_operator(op, pin, client)

    @app.post("/api/session")
    def new_session(request: Request, body: dict = Body(...)):
        """Exchange operator id + PIN for a session token (idle expiry 15 min). The console never stores the PIN."""
        op = check_operator(str(body.get("operator") or ""), str(body.get("pin") or ""),
                            request.client.host if request.client else "?")
        token = secrets.token_urlsafe(24)
        with lock:
            sessions[token] = {"op": op, "last": time.time()}
        _audit(op, "login", {})
        return {"token": token, "operator": op, "idle_expiry_s": IDLE_S}

    @app.delete("/api/session")
    def end_session(request: Request):
        h = request.headers.get("authorization", "")
        with lock:
            s = sessions.pop(h[7:], None) if h.lower().startswith("bearer ") else None
        if s:
            _audit(s["op"], "logout", {})
        return {"ok": True}

    # ---- pages ------------------------------------------------------------------------------
    NO_CACHE = {"Cache-Control": "no-cache"}   # always revalidate: a console must never run a stale build

    def page(name: str) -> Response:
        path = web / name
        if not path.is_file():
            return PlainTextResponse(f"frontend/{name} is not installed on this server.", status_code=503, headers=NO_CACHE)
        return FileResponse(path, media_type="text/html", headers=NO_CACHE)

    @app.get("/", include_in_schema=False)
    def panel():
        """The control-room screen."""
        if project:
            home = (rt.settings.root.parent / "index.html").read_text(encoding="utf-8")
            links = '<a class="l" href="/app/">Cameras</a><a class="l" href="/control-room/">Control room</a>'
            return HTMLResponse(home.replace("<!-- project-navigation -->", links, 1),
                                headers=NO_CACHE)
        return page("panel.html")

    @app.get("/control-room/", include_in_schema=False)
    def control_room():
        return page("panel.html")

    if project:
        twin = rt.settings.root.parent
        if platform is not None:
            @app.get("/twin/", include_in_schema=False)
            def live_bridge():
                html = (twin / "twin/index.html").read_text(encoding="utf-8")
                return HTMLResponse(html.replace('name="eris-platform" content=""',
                                                 'name="eris-platform" content="/eris"', 1), headers=NO_CACHE)

        app.mount("/twin", Static(twin / "twin", "no-cache", html=True), name="bridge")
        app.mount("/media", Static(twin / "media", "no-cache"), name="camera-media")

        @app.get("/app/", include_in_schema=False)
        def camera_watch():
            html = (twin / "web/dist/index.html").read_text(encoding="utf-8")
            html = html.replace('name="eris-control-room" content=""', 'name="eris-control-room" content="/control-room/"', 1)
            if platform is not None:
                html = html.replace('name="eris-platform" content=""', 'name="eris-platform" content="/eris"', 1)
            return HTMLResponse(html, headers=NO_CACHE)

        app.mount("/app", Static(twin / "web/dist", "no-cache"), name="camera-watch")


    @app.get("/console", include_in_schema=False)
    def console():
        return page("console.html")

    @app.get("/about", include_in_schema=False)
    def about():
        """The original 3D landing page, kept for reference. It loads its libraries from a CDN, so it needs the
        internet; the control screen at / does not."""
        home = rt.settings.root.parent / "index.html"
        return FileResponse(home, headers=NO_CACHE) if home.is_file() else page("about.html")

    # The screen's own scripts and styles are revalidated on every load (no stale module during development);
    # the vendored three.js and fonts only change with a new version, so they may be cached.
    app.mount("/panel", Static(web / "panel", "no-cache"), name="panel")
    app.mount("/vendor", Static(web / "vendor", "public, max-age=86400"), name="vendor")

    # ---- system -------------------------------------------------------------------------------
    @app.get("/api/health")
    def health():
        out = {"status": "ok", "ts": iso(time.time()), "telemetry_ok": rt.telemetry.telemetry_ok(), "database": rt.db.ping()}
        if getattr(rt, "drift", None) is not None:
            out["drift"] = rt.drift.summary()
        return out

    @app.get("/api/sync")
    def sync_status():
        """Shore copy: enabled (a shore URL is set), rows queued and sent, last success and last error."""
        st = rt.sync.status()
        st["last_success_ts"] = iso(st["last_success_ts"]) if st["last_success_ts"] else None
        st["next_try_ts"] = iso(st["next_try_ts"]) if st["next_try_ts"] else None
        return st

    @app.get("/api/drift")
    def drift():
        """PSI and KS of detector confidences per camera and telemetry residuals against the start-up reference."""
        return rt.drift.report()

    @app.get("/api/system")
    def system():
        return rt.system()

    @app.get("/api/vessel")
    def vessel():
        return {"name": rt.vessel.name, "spaces": rt.vessel.spaces,
                "cameras": [{k: v for k, v in c.items() if k != "source"} for c in rt.vessel.cameras],
                "sensors": rt.vessel.sensors, "operators": rt.registry.operator_list()}

    # ---- alerts -----------------------------------------------------------------------------
    @app.get("/api/control-room/summary")
    def camera_watch_summary():
        """The same saved alerts the operator sees, without copying incidents or evidence files."""
        fields = ("id", "title", "hazard", "camera", "space", "status", "created_ts", "ack_ts", "resolved_ts")
        incidents = rt.alerts.incidents()
        state = "fault" if incidents["state"] == "normal" and incidents["faults"] else incidents["state"]
        return {"state": state,
                "alerts": [{key: row[key] for key in fields} for row in rt.alerts.list(limit=60)]}

    @app.get("/api/alerts")
    def alerts(status: str | None = None, hazard: str | None = None, limit: int = 100):
        return rt.alerts.list(status=status, hazard=hazard, limit=max(1, min(limit, 500)))

    @app.get("/api/alerts/{alert_id}")
    def alert(alert_id: str):
        a = rt.alerts.get(alert_id)
        if a is None:
            raise HTTPException(404, "alert not found")
        return {**a, "actions": rt.governor.actions(alert_id=alert_id), "provenance": rt.graph.subgraph(alert_id, max_depth=3)}

    # ---- incidents: what the control-room screen shows -------------------------------------------
    @app.get("/api/incidents")
    def incidents():
        """Open alerts grouped by space, the faults apart, and the overall state (normal/caution/warning/alarm)."""
        out = rt.alerts.incidents()
        scenario = getattr(rt, "active_scenario", None)
        if scenario and scenario["name"] in SCENARIO_CLIPS and rt.perception is not None:
            # A recording plays once and the camera then goes back to its own picture: it is not running any more.
            cam = rt.perception.cameras.get(SCENARIO_CLIPS[scenario["name"]][0])
            is_default = getattr(rt.perception, "is_default", None)
            if cam is not None and is_default is not None and is_default(cam):
                scenario = rt.active_scenario = None
        out["demo"] = {"mode": bool(rt.settings.demo_mode), "scenario": scenario["name"] if scenario else None,
                       "scenario_title": scenario["title"] if scenario else None,
                       "started_ts": scenario["started_ts"] if scenario else None}
        return out

    @app.post("/api/incidents/{space}/acknowledge")
    def incident_acknowledge(request: Request, space: str, body: dict = Body(default={})):
        """Acknowledge every alert of the incident in a space. Same sign-in as acknowledging one alert."""
        op = operator(body, request)
        try:
            return rt.alerts.acknowledge_incident(space, op, body.get("note"))
        except AlertError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    @app.post("/api/alerts/{alert_id}/{verb}")
    def alert_verb(request: Request, alert_id: str, verb: str, body: dict = Body(default={})):
        op = operator(body, request)
        try:
            if verb in ("ack", "acknowledge"):
                return rt.alerts.acknowledge(alert_id, op, body.get("note"))
            if verb == "resolve":
                return rt.alerts.resolve(alert_id, op, body.get("disposition"), body.get("note"))
        except AlertError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        raise HTTPException(404, "unknown verb")

    # ---- questions: read-only answers with citations (llm/qa.py) ---------------------------------------------
    @app.post("/api/ask")
    def ask(request: Request, body: AskBody):
        """Answer a question about the boat from the procedure passages and the live state, with citations.
        Open like the other reads; it changes nothing and never asks the governor for an action."""
        question = body.question.strip()
        if not question:
            raise HTTPException(422, "Type a question.")
        if not rt.qa.limit.allow(request.client.host if request.client else "?"):
            raise HTTPException(429, "Too many questions. Wait a minute and ask again.")
        try:
            return rt.qa.ask(question)
        except Exception:  # noqa: BLE001 - the reason goes to the log, not to the screen
            log.exception("question could not be answered")
            raise HTTPException(500, "The question could not be answered just now.") from None

    # ---- governor -----------------------------------------------------------------------------
    @app.get("/api/governor/actions")
    def actions(limit: int = 100):
        return {"pending": rt.governor.pending(), "recent": rt.governor.actions(limit=max(1, min(limit, 500))),
                "actuators": rt.actuators.history(30), "catalogue": rt.policy["actions"],
                "approver_roles": rt.policy.get("approver_roles") or {}}

    @app.post("/api/governor/actions")
    def propose(request: Request, body: dict = Body(...)):
        """Ask for an action. The proposer field is recorded; it never changes what is allowed."""
        op = operator(body, request)
        action = {"id": new_id("act"), "type": "action.proposed", "source": f"operator:{op}", "ts": r3(rt.clock.now()),
                  "schema_version": "1.0", "action": body.get("action"), "hazard": body.get("hazard"),
                  "space": body.get("space", "engine_room"), "alert_id": body.get("alert_id"), "event_id": body.get("event_id"),
                  "proposer": f"operator:{op}", "claimed_impact": body.get("claimed_impact"),
                  "cited_evidence": body.get("cited_evidence") or [], "rationale": body.get("rationale", ""),
                  "explanation_id": None}
        try:
            return rt.governor.submit(action)
        except GovernorError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/governor/actions/{action_id}/{kind}")
    def approve(request: Request, action_id: str, kind: str, body: dict = Body(default={})):
        """Approve, confirm or reject a pending action. Returns the signed decision plus ``approval``: whether
        this person's answer counted (it does not when their role may not approve an action of that level)."""
        op = operator(body, request)
        try:
            decision, receipt = rt.governor.answer(action_id, op, kind)
        except GovernorError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {**decision, "approval": receipt}

    @app.get("/api/governor/actions/{action_id}")
    def action(action_id: str):
        a = rt.governor.action(action_id)
        if a is None:
            raise HTTPException(404, "action not found")
        return {**a, "decisions": rt.governor.decisions_for(action_id)}

    # ---- cameras ---------------------------------------------------------------------------
    @app.get("/api/cameras")
    def cameras():
        return rt.perception.status() if rt.perception else {"cameras": []}

    @app.get("/api/cameras/{camera_id}/frame.jpg")
    def frame(camera_id: str):
        f = rt.buffer.latest(camera_id)
        if f is None:
            raise HTTPException(404, "no frame yet")
        return Response(f[1], media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.get("/api/cameras/{camera_id}/stream")
    async def mjpeg(camera_id: str, request: Request):
        async def gen():
            last = None
            while not await request.is_disconnected():
                f = rt.buffer.latest(camera_id)
                if f is not None and f[0] != last:
                    last = f[0]
                    yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + f[1] + b"\r\n"
                await asyncio.sleep(0.1)
        return StreamingResponse(gen(), media_type="multipart/x-mixed-replace; boundary=frame")

    @app.post("/api/cameras/{camera_id}/control")
    def camera_control(request: Request, camera_id: str, body: dict = Body(...)):
        operator(body, request)
        try:
            rt.perception.control(camera_id, {k: v for k, v in body.items() if k not in ("operator", "pin")})
        except (KeyError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"ok": True}

    @app.get("/api/footage")
    def footage():
        """The real video library (data/video/catalog.json)."""
        return catalogue.clips()

    @app.post("/api/cameras/{camera_id}/footage")
    def play_footage(request: Request, camera_id: str, body: dict = Body(...)):
        operator(body, request)
        path = str(body.get("path") or "")
        if path == "default":       # put the camera's own (vessel.yaml) picture back
            spec, msg = None, {"cmd": "default"}
        elif path == "synthetic":
            spec = {"type": "synthetic", "seed": 7, "fps": 10}
            msg = {"cmd": "source", "source": spec}
        else:   # only clips listed in the catalogue can be played: no arbitrary files from disk
            if path not in catalogue.paths():
                raise HTTPException(422, "not a clip in the footage catalogue")
            # Played once: when the clip ends the camera returns to its default source.
            spec = {"type": "file", "path": path, "loop": False}
            msg = {"cmd": "source", "source": spec}
        try:
            rt.perception.control(camera_id, msg)
        except (KeyError, ValueError, OSError, AttributeError) as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"ok": True, "camera": camera_id, "source": spec or rt.perception.cameras[camera_id].source_spec}

    # ---- telemetry ---------------------------------------------------------------------------
    @app.get("/api/telemetry")
    def telemetry():
        return rt.telemetry.status()

    @app.get("/api/telemetry/{sensor_id}/series")
    def series(sensor_id: str, seconds: float = 600):
        return {"sensor_id": sensor_id, "points": rt.telemetry.series(sensor_id, seconds)}

    @app.post("/api/telemetry/fault")
    def telemetry_fault(request: Request, body: dict = Body(...)):
        operator(body, request)
        try:
            return rt.sim.inject(body["kind"], body.get("target"), body.get("magnitude"), body.get("ramp_s"), body.get("duration_s"))
        except (KeyError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc

    # ---- hot-work permits ------------------------------------------------------------------------
    @app.get("/api/hot-work")
    def hot_work_list():
        now = rt.clock.now()
        return [p for p in rt.events.permits.values() if p["until"] >= now]

    @app.post("/api/hot-work")
    def hot_work_declare(request: Request, body: dict = Body(...)):
        """Declare hot work (welding, cutting) in a space for up to 4 hours. Only then is a small flame next to a person set aside."""
        op = operator(body, request)
        sp = str(body.get("space") or "")
        if sp not in {s["id"] for s in rt.vessel.spaces}:
            raise HTTPException(422, "unknown space")
        minutes = max(5.0, min(float(body.get("minutes") or 60), 240.0))
        p = rt.events.declare_hot_work(sp, rt.clock.now() + minutes * 60, op)
        _audit(op, "hot_work_permit", {"space": sp, "minutes": minutes})
        return p

    @app.delete("/api/hot-work/{space_id}")
    def hot_work_end(request: Request, space_id: str):
        op = operator({}, request)
        rt.events.end_hot_work(space_id)
        _audit(op, "hot_work_end", {"space": space_id})
        return {"ok": True}

    # ---- evidence ------------------------------------------------------------------------------
    @app.get("/api/evidence/{name}")
    def evidence(name: str):
        path = (rt.settings.evidence_dir / name).resolve()
        if path.parent != rt.settings.evidence_dir.resolve() or not path.exists():
            raise HTTPException(404, "no such file")
        return FileResponse(path)

    # ---- demo scenarios and failure injection ------------------------------------------------------
    def available(name: str) -> bool:
        recording = SCENARIO_CLIPS.get(name) or SCENARIO_LOOPS.get(name)
        return not recording or (rt.settings.root / recording[1]).is_file()

    @app.get("/api/demo")
    def demo_list():
        return {name: text for name, text in SCENARIOS.items() if available(name)}

    @app.get("/api/demo/script")
    def demo_script():
        """The presenter's script: which scenario to start, what to say, and what the screen then shows."""
        steps = [step for step in DEMO_SCRIPT if not step["scenario"] or available(step["scenario"])]
        return [{"step": i, **step} for i, step in enumerate(steps, 1)]

    @app.post("/api/demo/{name}")
    def demo(request: Request, name: str, body: dict = Body(default={})):
        operator(body, request)
        if name not in SCENARIOS:
            raise HTTPException(404, "unknown scenario")
        if not available(name):
            raise HTTPException(422, "The recording for this scenario is unavailable on this machine")
        try:
            run_scenario(rt, name)
        except (KeyError, ValueError, OSError) as exc:      # a clip that is not on this machine, a camera not fitted
            raise HTTPException(422, f"could not start '{name}': {exc}") from exc
        return {"ok": True, "scenario": name, "title": SCENARIO_TITLES.get(name, name), "description": SCENARIOS[name]}

    # ---- live feed ---------------------------------------------------------------------------
    @app.get("/api/stream")
    async def stream(request: Request):
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue(maxsize=500)

        def push(topic: str, payload: dict) -> None:
            loop.call_soon_threadsafe(lambda: q.full() or q.put_nowait((topic, payload)))

        sub = f"sse.{id(q)}"
        for t in STREAM_TOPICS:
            rt.bus.subscribe(t, push, sub)

        async def gen():
            yield "retry: 3000\n\n"
            try:
                while not await request.is_disconnected():
                    try:
                        topic, payload = await asyncio.wait_for(q.get(), timeout=15)
                    except asyncio.TimeoutError:
                        yield ": keep-alive\n\n"
                        continue
                    yield f"event: {topic.split('/')[0]}\ndata: {json.dumps({'topic': topic, 'data': payload}, default=str)}\n\n"
            finally:
                rt.bus.unsubscribe(sub)
        return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})

    @app.exception_handler(Exception)
    async def errors(request: Request, exc: Exception):
        log.exception("unhandled error on %s", request.url.path)   # details stay in the log, not in the response
        return JSONResponse({"detail": "internal error (see the server log)"}, status_code=500)

    return app


def clip_title(name: str) -> str:
    """The plain title of a recording scenario without its "Recording: " prefix (the screen adds that word)."""
    title = SCENARIO_TITLES[name].removeprefix("Recording: ")
    return title[:1].upper() + title[1:]


def run_scenario(rt, name: str) -> None:
    """Start a demo scenario. Recordings play once and the camera then returns to its vessel.yaml source;
    ``reset`` puts everything back to normal and closes the alarms the demo raised."""
    cam = lambda c, **m: rt.perception.control(c, m)  # noqa: E731
    if name == "reset":
        reset_demo(rt)
        return
    if name in SCENARIO_CLIPS:
        camera, path = SCENARIO_CLIPS[name]
        if camera not in rt.perception.cameras:
            raise KeyError(f"camera {camera} is not fitted")
        # The plain title the presenter's step shows goes with the clip, so the screen and the script name it alike.
        cam(camera, cmd="source", source={"type": "file", "path": path, "loop": False, "title": clip_title(name)})
        if name in SCENARIO_READINGS:
            kind, space, size, delay = SCENARIO_READINGS[name]
            rt.sim.inject(kind, space, magnitude=size, delay_s=delay)
    else:
        if name in SCENARIO_LOOPS:
            camera, path, title = SCENARIO_LOOPS[name]
            if camera not in rt.perception.cameras:
                raise KeyError(f"camera {camera} is not fitted")
            if name == "hot_work":   # the permit a crew would file, open before the torch shows on camera
                rt.events.declare_hot_work("engine_room", rt.clock.now() + 600, "demo scenario")
            cam(camera, cmd="source", source={"type": "file", "path": path, "loop": True, "title": title})
        synthetic_on = {"smoke": "cam-er-1", "fire": "cam-er-1", "loose_object": "cam-gr-1"}
        if name in synthetic_on and rt.perception.cameras[synthetic_on[name]].source.scene is None:
            # These three still use the drawn scene (API only, not in the demo script); real fire is real_*.
            cam(synthetic_on[name], cmd="source", source={"type": "synthetic", "seed": 7, "fps": 10})
        if name == "smoke":
            cam("cam-er-1", cmd="effect", kind="smoke")
            rt.sim.inject("smoke", "engine_room", magnitude=0.5, ramp_s=40)
        elif name == "fire":
            cam("cam-er-1", cmd="effect", kind="fire")
            rt.sim.inject("fire", "engine_room")
        elif name == "leak":
            rt.sim.inject("flooding", "engine_room", magnitude=0.15)
        elif name == "overheat":
            rt.sim.inject("raw_water_blockage", magnitude=0.5, ramp_s=90)
            # The drawn hot spot on the thermal camera starts 45 s later (450 frames at 10 per second) and then
            # grows: the casing heats up after the cooling flow has fallen, so the readings give the first warning.
            cam("cam-er-3-ir", cmd="effect", kind="overheating", params={"start": OVERHEAT_HOT_SPOT_DELAY_FRAMES})
        elif name == "camera_cut":
            cam("cam-er-1", cmd="fault", fault="cut")
        elif name == "gateway_down":
            rt.telemetry.paused = True
        elif name == "loose_object":
            cam("cam-gr-1", cmd="effect", kind="loose_object")
    rt.active_scenario = {"name": name, "title": SCENARIO_TITLES.get(name, name), "started_ts": r3(rt.clock.now())}


def reset_demo(rt) -> list[str]:
    """Back to normal: every camera on its vessel.yaml source with no drawn effect and no injected fault, the
    engine model at steady normal readings, the telemetry gateway running, welding permits ended, and the
    alarms the demo raised closed as tests by ``system:reset``. Returns the ids of the alerts closed.

    In demo mode every open alert is closed (the whole vessel is a demonstration). With ``demo_mode`` off, an
    alert whose source was a live camera or sensor is kept."""
    if rt.perception is not None:
        for camera in rt.perception.cameras:
            rt.perception.control(camera, {"cmd": "default"})
            rt.perception.control(camera, {"cmd": "clear"})
    rt.events.restart(rt.clock.now())      # open camera events end here: the same scenario run again is a new event
    rt.sim.clear()
    rt.sim.command("reset")
    rt.telemetry.restore_normal()
    rt.telemetry.paused = False
    for sp in list(rt.events.permits):
        rt.events.end_hot_work(sp)
    rt.active_scenario = None
    return rt.alerts.close_open("system:reset", "Closed by the demo reset.", keep_live=not rt.settings.demo_mode)
