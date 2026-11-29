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
