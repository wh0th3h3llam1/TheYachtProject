"""The control-room screen's backend: pages and static files, calm defaults, provenance, incidents, reset."""
import time

import pytest
from fastapi.testclient import TestClient

from eris_monitor.alerts import load_alarm_policy
from eris_monitor.alerts.service import AlertError, AlertService
from eris_monitor.config import ROOT, Settings
from eris_monitor.db.models import AlertRow, Audit, EventRow
from eris_monitor.footage import FootageCatalogue, describe_source
from eris_monitor.registry import load_vessel
from eris_monitor.telemetry.service import load_telemetry_policy
from eris_monitor.util import new_id, r3

VESSEL = load_vessel(ROOT / "config" / "vessel.yaml")
PINS = {o["id"]: o["pin"] for o in VESSEL.operators}       # demo PINs come from config/vessel.yaml, never from here


# ---- pages and static files -----------------------------------------------------------------------------
@pytest.fixture(scope="module")
def site(tmp_path_factory):
    """A server whose web folder is a scratch copy, so the test does not depend on files still being written."""
    from eris_monitor.api import create_app
    from eris_monitor.runtime import Runtime
    root = tmp_path_factory.mktemp("root")
    from eris_monitor.api import SCENARIO_CLIPS, SCENARIO_LOOPS
    for recording in [*SCENARIO_CLIPS.values(), *SCENARIO_LOOPS.values()]:
        path = root / recording[1]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    web = root / "frontend"
    (web / "panel" / "js").mkdir(parents=True)
    (web / "vendor" / "fonts").mkdir(parents=True)
    (web / "panel.html").write_text("<!doctype html><title>panel</title>", encoding="utf-8")
    (web / "about.html").write_text("<!doctype html><title>about</title>", encoding="utf-8")
    (web / "console.html").write_text("<!doctype html><title>console</title>", encoding="utf-8")
    (web / "panel" / "panel.css").write_text("body{}", encoding="utf-8")
    (web / "panel" / "js" / "app.js").write_text("export const a = 1;", encoding="utf-8")
    (web / "vendor" / "three.module.min.js").write_text("export const REVISION = 'test';", encoding="utf-8")
    (web / "vendor" / "fonts" / "b612-latin-400-normal.woff2").write_bytes(b"wOF2\x00\x01")
    (root / "secret.txt").write_text("outside the web folder", encoding="utf-8")
    var = tmp_path_factory.mktemp("var")
    s = Settings(root=root, var_dir=var, database_url=f"sqlite:///{(var / 't.db').as_posix()}")
    rt = Runtime(s, commission_s=60, with_cameras=False, with_models=False)
    with TestClient(create_app(rt)) as c:
        c.rt, c.web = rt, web
        yield c
    rt.db.dispose()


def test_the_root_is_the_control_room_screen_and_the_other_pages_keep_their_place(site):
    for url, title in (("/", "panel"), ("/console", "console")):
        r = site.get(url)
        assert r.status_code == 200 and f"<title>{title}</title>" in r.text, url
        assert r.headers["content-type"].startswith("text/html") and r.headers["cache-control"] == "no-cache"
    # the original landing page is kept at /about for reference (it needs the internet for its libraries)
    assert site.get("/about").status_code == 200 and site.get("/about.html").status_code == 404


def test_a_page_that_is_not_installed_says_so_instead_of_crashing(site):
    (site.web / "console.html").rename(site.web / "console.html.off")
    try:
        r = site.get("/console")
        assert r.status_code == 503 and "console.html" in r.text
    finally:
        (site.web / "console.html.off").rename(site.web / "console.html")


def test_static_files_have_the_right_type_and_cache_rule(site):
    js = site.get("/panel/js/app.js")
    assert js.status_code == 200 and js.headers["content-type"].startswith("text/javascript")
    assert js.headers["cache-control"] == "no-cache"                 # a module is never served stale
    css = site.get("/panel/panel.css")
    assert css.headers["content-type"].startswith("text/css") and css.headers["cache-control"] == "no-cache"
    three = site.get("/vendor/three.module.min.js")
    assert three.status_code == 200 and three.headers["content-type"].startswith("text/javascript")
    assert "max-age" in three.headers["cache-control"]               # vendored files may be cached
    font = site.get("/vendor/fonts/b612-latin-400-normal.woff2")
    assert font.status_code == 200 and font.headers["content-type"] == "font/woff2"


@pytest.mark.parametrize("url", ["/panel/%2e%2e/%2e%2e/secret.txt", "/panel/..%2f..%2fsecret.txt", "/vendor/%2e%2e/panel.html",
                                 "/panel/..%5c..%5csecret.txt", "/vendor/C:/Windows/win.ini", "/panel/missing.js",
                                 "/vendor//etc/passwd"])
def test_static_routes_serve_nothing_outside_their_folder(site, url):
    r = site.get(url)
    assert r.status_code == 404 and "outside the web folder" not in r.text


# ---- calm by default ---------------------------------------------------------------------------------------
def test_every_camera_starts_on_a_calm_looping_picture():
    cams = {c["id"]: c for c in VESSEL.cameras}
    assert cams["cam-er-1"]["source"] == {"type": "file", "path": "data/cctv/yacht_engine_room_normal.mp4"}
    assert cams["cam-gr-1"]["source"]["path"] == "data/cctv/caperay_generator_sets_normal.mp4"   # real, public domain
    ir = cams["cam-er-3-ir"]["source"]                                  # drawn sensor over a still made from a real frame
    assert ir["type"] == "synthetic" and ir["background"] == "data/cctv/thermal_engine_room_base.png"
    assert cams["cam-berth-1"]["source"]["path"] == "data/cctv/ntsb_sunny_isles_marina_normal_night.mp4"
    for c in VESSEL.cameras:
        assert "fire" not in str(c["source"].get("path", "")) and "eisenhower" not in str(c["source"].get("path", ""))
        assert c["source"].get("loop", True) is True                 # default sources keep looping
    assert {c["id"]: c["short_name"] for c in VESSEL.cameras} == {
        "cam-er-1": "Forward camera", "cam-er-3-ir": "Thermal camera", "cam-gr-1": "Generator room camera",
        "cam-berth-1": "Berth camera"}
    assert all(s["short_name"][0].isupper() for s in VESSEL.sensors)


def test_the_engine_fire_recording_is_a_scenario_of_its_own_and_scenario_clips_play_once():
    from eris_monitor.api import DEMO_SCRIPT, SCENARIO_CLIPS, SCENARIO_TITLES, SCENARIOS
    assert SCENARIO_CLIPS["real_engine_fire"] == ("cam-er-1", "data/cctv/eisenhower_main_engine.mp4")
    assert SCENARIO_CLIPS["real_ship_fire"] == ("cam-er-1", "data/cctv/eisenhower_aux_boiler.mp4")   # kept
    assert set(SCENARIO_TITLES) == set(SCENARIOS) and set(SCENARIO_CLIPS) <= set(SCENARIOS)
    from eris_monitor.api import SCENARIO_LOOPS
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    assert set(SCENARIO_LOOPS) == {"leak", "hot_work"}            # real footage, not drawn scenes
    assert all((root / path).is_file() for _, path, _ in SCENARIO_LOOPS.values())
    assert not any("computer-drawn" in SCENARIO_TITLES[s["scenario"]] for s in DEMO_SCRIPT if s["scenario"])
    assert {s["scenario"] for s in DEMO_SCRIPT} - {None} <= set(SCENARIOS)    # the script lists only what exists


class Recorder:
    """Stands in for the perception service: remembers what the scenarios asked the cameras to do."""

    def __init__(self, cameras):
        self.calls, self.cameras = [], {c: type("Cam", (), {"source": type("Src", (), {"scene": None})()})() for c in cameras}

    def control(self, camera, msg):
        self.calls.append((camera, msg))


def test_a_recording_scenario_plays_its_clip_once_and_reset_restores_every_camera(site):
    from eris_monitor.api import run_scenario
    rt = site.rt
    rt.perception = Recorder(["cam-er-1", "cam-er-3-ir", "cam-gr-1", "cam-berth-1"])
    try:
        run_scenario(rt, "real_engine_fire")
        # the clip carries the plain title the presenter's step shows, without the word the screen adds itself
        assert rt.perception.calls == [("cam-er-1", {"cmd": "source", "source": {
            "type": "file", "path": "data/cctv/eisenhower_main_engine.mp4", "loop": False,
            "title": "Ship engine-room fire (President Eisenhower, 2021)"}})]
        assert describe_source(rt.perception.calls[0][1]["source"]) == {
            "kind": "recording", "title": "Ship engine-room fire (President Eisenhower, 2021)"}
        assert rt.active_scenario["name"] == "real_engine_fire"
        rt.events.declare_hot_work("engine_room", rt.clock.now() + 600, "test")
        rt.sim.inject("fire", "engine_room")
        rt.telemetry.paused = True
        rt.perception.calls.clear()
        run_scenario(rt, "reset")
        assert [(c, m["cmd"]) for c, m in rt.perception.calls] == [
            (c, cmd) for c in ("cam-er-1", "cam-er-3-ir", "cam-gr-1", "cam-berth-1") for cmd in ("default", "clear")]
        assert rt.sim.active() == [] and rt.telemetry.paused is False and rt.events.permits == {}
        assert rt.active_scenario is None
    finally:
        rt.perception = None


# ---- one clip, then back to the default picture ----------------------------------------------------------------
def test_a_clip_that_ends_hands_the_camera_back_to_its_default_source(world, tmp_path):
    import cv2
    import numpy as np

    from eris_monitor.perception import MemoryFrameBuffer, PerceptionService
    from eris_monitor.registry import Vessel
    clip = tmp_path / "short.avi"
    out = cv2.VideoWriter(str(clip), cv2.VideoWriter_fourcc(*"MJPG"), 15.0, (160, 120))
    if not out.isOpened():
        pytest.skip("this OpenCV build cannot write a test clip")
    rng = np.random.default_rng(0)
    for _ in range(6):
        out.write(rng.integers(0, 255, (120, 160, 3), dtype=np.uint8))
    out.release()
    vessel = Vessel(spaces=[{"id": "engine_room", "name": "Engine room", "attended": True}])
    svc = PerceptionService(world.bus, world.clock, world.keys, vessel, Settings(), MemoryFrameBuffer(60))
    cam = svc.add_camera({"id": "cam-er-1", "short_name": "Forward camera", "space": "engine_room", "sensor_type": "camera",
                          "source": {"type": "synthetic", "seed": 7, "fps": 30}})
    assert svc.camera_status(cam, world.now)["source"] == {"kind": "simulated", "title": "Computer-drawn scene"}
    assert svc.camera_status(cam, world.now)["is_default"] is True
    svc.control("cam-er-1", {"cmd": "source", "source": {"type": "file", "path": str(clip), "loop": False, "title": "Test clip"}})
    st = svc.camera_status(cam, world.now)
    assert st["source"] == {"kind": "recording", "title": "Test clip"} and st["is_default"] is False
    svc.start()
    try:
        end = time.time() + 10
        while time.time() < end and not svc.is_default(cam):
            time.sleep(0.05)
        assert svc.is_default(cam) and cam.finished is False        # back on the drawn scene, and still reading
        seen = cam.frames_in
        time.sleep(0.4)
        assert cam.frames_in > seen
        assert svc.camera_status(cam, world.now)["source"]["kind"] == "simulated"
    finally:
        svc.stop()


def test_a_frame_of_the_old_picture_is_not_given_to_the_new_analyzer_after_a_source_change(world):
    """Seen live: the welding scenario changed the forward camera from a recording to the drawn scene, one frame of
    the recording was still on its way, the new analyzer took it as its background, and a leak was reported."""
    import threading

    import numpy as np

    from eris_monitor.perception import MemoryFrameBuffer, PerceptionService
    from eris_monitor.registry import Vessel
    vessel = Vessel(spaces=[{"id": "engine_room", "name": "Engine room", "attended": True}])
    svc = PerceptionService(world.bus, world.clock, world.keys, vessel, Settings(), MemoryFrameBuffer(60))
    cam = svc.add_camera({"id": "cam-er-1", "space": "engine_room", "sensor_type": "camera",
                          "source": {"type": "synthetic", "seed": 7, "fps": 10}})
    old_analyzer, frame = cam.analyzer, np.zeros((120, 160, 3), dtype=np.uint8)
    before = cam.source_gen
    svc.control("cam-er-1", {"cmd": "source", "source": {"type": "synthetic", "seed": 3, "fps": 10}})
    assert cam.source_gen == before + 1 and cam.analyzer is not old_analyzer
    given = []
    svc.process_frame = lambda *a, **k: given.append(k.get("analyzer"))
    cam.slot.put((frame, world.now, {}, before))                 # read before the change, delivered after it
    worker = threading.Thread(target=svc._worker, args=(cam,), daemon=True)
    worker.start()
    try:
        time.sleep(0.6)
        assert given == []
        cam.slot.put((frame, world.now, {}, cam.source_gen))
        end = time.time() + 5
        while time.time() < end and not given:
            time.sleep(0.05)
        assert given == [cam.analyzer]
    finally:
        svc._stop.set()
        worker.join(3)


# ---- provenance --------------------------------------------------------------------------------------------------
def test_a_source_is_live_a_recording_or_simulated_and_recordings_carry_a_title(tmp_path):
    (tmp_path / "data" / "video").mkdir(parents=True)
    (tmp_path / "data" / "cctv").mkdir(parents=True)
    (tmp_path / "data" / "cctv" / "a.mp4").write_bytes(b"x")
    (tmp_path / "data" / "video" / "catalog.json").write_text(
        '{"clips": [{"path": "data/cctv/a.mp4", "title": "A real clip"}, {"path": "data/cctv/gone.mp4", "title": "Missing"}]}',
        encoding="utf-8")
    cat = FootageCatalogue(tmp_path)
    assert [c["path"] for c in cat.clips()] == ["data/cctv/a.mp4"]             # only clips that are on this machine
    assert describe_source({"type": "file", "path": "data/cctv/a.mp4"}, "rgb", cat) == {"kind": "recording", "title": "A real clip"}
    assert describe_source({"type": "file", "path": "data/cctv/b.mp4"}, "rgb", cat) == {"kind": "recording", "title": "b.mp4"}
    assert describe_source({"type": "file", "path": "x.mp4", "title": "Named"}, "rgb", cat)["title"] == "Named"
    assert describe_source({"type": "synthetic", "seed": 3}, "rgb", cat) == {"kind": "simulated", "title": "Computer-drawn scene"}
    assert describe_source({"type": "synthetic"}, "thermal", cat) == {"kind": "simulated", "title": "Simulated thermal image"}
    assert describe_source({"type": "rtsp", "url": "rtsp://camera"}, "rgb", cat) == {"kind": "live", "title": None}


SOURCES = {"cam-er-1": {"kind": "recording", "title": "A recorded ship fire"},
           "cam-gr-1": {"kind": "simulated", "title": "Computer-drawn scene"},
           "cam-berth-1": {"kind": "live", "title": None}}


def source_of(camera, sensor_id, legacy=False):
    if camera:
        return SOURCES.get(camera, {"kind": "live", "title": None})
    return {"kind": "simulated", "title": "Simulated engine model"} if sensor_id != "governor" else {"kind": "live", "title": None}


@pytest.fixture()
def desk(world):
    """The alert service on the shipped vessel file, fed with confirmed events directly."""
    for sp in VESSEL.sensors + VESSEL.cameras:
        world.registry.register_sensor(sp["id"], name=sp["name"], sensor_type=sp["sensor_type"], space=sp["space"],
                                       quantity=sp.get("quantity"), unit=sp.get("unit"))
    world.alerts = AlertService(world.bus, world.db, world.clock, load_alarm_policy(), vessel=VESSEL, registry=world.registry,
                                source_of=source_of, limits=load_telemetry_policy()["alarm_limits"])
    world.alerts.start()

    def raise_event(hazard, space="engine_room", camera=None, sensor_id=None, origin=None, confidence=0.95, note=None):
        world.clock.advance(1.0)
        ev = {"id": new_id("evt"), "type": "event.confirmed", "source": "test", "ts": r3(world.now), "schema_version": "1.0",
              "hazard": hazard, "space": space, "camera": camera, "sensor_id": sensor_id or camera,
              "origin": origin or ("vision" if camera else "telemetry"), "start_ts": r3(world.now - 0.5),
              "peak_confidence": confidence, "mode": "hysteresis", "detectors": ["test"], "note": note}
        world.bus.publish("events/confirmed", ev)
        return next(a for a in world.alerts.list() if a["event_id"] == ev["id"])

    world.raise_event = raise_event
    return world


def test_every_alert_says_whether_it_is_live_a_recording_or_simulated(desk):
    fire = desk.raise_event("fire", camera="cam-er-1")
    smoke = desk.raise_event("smoke", sensor_id="er-smoke")
    assert fire["source"] == {"kind": "recording", "title": "A recorded ship fire"}
    assert smoke["source"] == {"kind": "simulated", "title": "Simulated engine model"}
    assert desk.alerts.get(fire["id"])["source"] == fire["source"]
    published = [p for t, p in desk.messages if t == "alerts/new"]
    assert [p["source"]["kind"] for p in published] == ["recording", "simulated"]
    # the label is stored with the alert: what the camera shows later does not rewrite history
    SOURCES["cam-er-1"] = {"kind": "simulated", "title": "Computer-drawn scene"}
    try:
        assert desk.alerts.get(fire["id"])["source"]["kind"] == "recording"
        assert desk.alerts.acknowledge(fire["id"], "engineer")["source"]["title"] == "A recorded ship fire"
    finally:
        SOURCES["cam-er-1"] = {"kind": "recording", "title": "A recorded ship fire"}


def test_an_alert_stored_before_sources_were_recorded_still_gets_a_kind(desk):
    with desk.db.write() as s:
        s.add(AlertRow(id="alr_old", event_id="evt_old", hazard="smoke", severity="high", status="active", space="engine_room",
                       camera="cam-gr-1", sensor_id="cam-gr-1", origin="vision", title="old", explanation="", start_ts=1.0,
                       created_ts=1.0, updated_ts=1.0, meta={}))
    assert desk.alerts.get("alr_old")["source"]["kind"] == "simulated"


# ---- incidents ---------------------------------------------------------------------------------------------------
def test_nothing_open_is_normal(desk):
    out = desk.alerts.incidents()
    assert out["state"] == "normal" and out["incidents"] == [] and out["faults"] == [] and isinstance(out["ts"], float)


def test_alerts_in_one_space_are_one_incident_named_after_the_most_serious(desk):
    drift = desk.raise_event("telemetry_anomaly", sensor_id="er-smoke", confidence=0.6)
    assert desk.alerts.incidents()["state"] == "caution"
    smoke = desk.raise_event("smoke", sensor_id="er-smoke", confidence=1.0)
    hot = desk.raise_event("overheating", sensor_id="er-air-temp", confidence=1.0)
    fire = desk.raise_event("fire", camera="cam-er-1", confidence=0.8)          # high, like the two sensor alarms
    motion = desk.raise_event("abnormal_motion", camera="cam-er-1", confidence=0.9)
    out = desk.alerts.incidents()
    assert out["state"] == "alarm" and len(out["incidents"]) == 1
    inc = out["incidents"][0]
    assert (inc["space"], inc["space_name"], inc["level"], inc["hazard"]) == ("engine_room", "Engine room", "ALARM", "fire")
    assert inc["headline"] == "Fire in the engine room"
    fire_steps = load_alarm_policy()["templates"]["fire"]["actions"]
    assert inc["do_this_now"] == fire_steps[0] and inc["steps"] == fire_steps    # from the policy template
    assert inc["lead_alert_id"] == fire["id"]
    assert set(inc["alert_ids"]) == {drift["id"], smoke["id"], hot["id"], fire["id"], motion["id"]}
    assert inc["started_ts"] == pytest.approx(drift["start_ts"])
    assert inc["source"] == {"kind": "recording", "title": "A recorded ship fire"}
    assert (inc["acknowledged"], inc["ack_by"], inc["ack_ts"]) == (False, None, None)
    # one line per camera or sensor, each with its most serious finding: the drift and the movement are folded in
    assert [(s["device_id"], s["device_name"], s["kind"], s["finding"], s["level"]) for s in inc["signals"]] == [
        ("cam-er-1", "Forward camera", "camera", "sees flame", "ALARM"),
        ("er-smoke", "Smoke detector", "sensor", "reads above its alarm limit", "ALARM"),
        ("er-air-temp", "Air temperature", "sensor", "reads above its alarm limit", "ALARM")]
    assert [s["alert_id"] for s in inc["signals"]] == [fire["id"], smoke["id"], hot["id"]]
    assert inc["evidence"] == {"snapshot_url": None, "clip_url": None, "alert_id": None}


def test_plain_words_for_what_a_camera_or_sensor_found(desk):
    desk.raise_event("low_oil_pressure", sensor_id="me-oil-pressure", confidence=1.0)
    inc = desk.alerts.incidents()["incidents"][0]
    assert inc["headline"] == "Low oil pressure in the engine room"
    assert inc["signals"][0]["finding"] == "reads below its alarm limit" and inc["signals"][0]["device_name"] == "Oil pressure"
    desk.raise_event("overheating", camera="cam-er-3-ir", confidence=0.8)
    desk.raise_event("leak", space="berth", camera="cam-berth-1", confidence=0.65)
    desk.raise_event("telemetry_anomaly", space="generator_room", sensor_id="er-bilge", confidence=0.6)
    by_space = {i["space"]: i for i in desk.alerts.incidents()["incidents"]}
    assert ("Thermal camera", "sees a hot spot") in [(s["device_name"], s["finding"]) for s in by_space["engine_room"]["signals"]]
    assert by_space["berth"]["headline"] == "Liquid on the floor in the berth and aft deck"
    assert by_space["berth"]["signals"][0]["finding"] == "sees liquid on the floor" and by_space["berth"]["level"] == "WARNING"
    assert by_space["generator_room"]["headline"] == "Unusual reading in the generator room"
    assert by_space["generator_room"]["signals"][0]["finding"] == "unusual reading"
    assert by_space["generator_room"]["level"] == "CAUTION"


def test_order_is_unacknowledged_first_then_level_then_newest(desk):
    desk.raise_event("fire", camera="cam-er-1")                                              # ALARM
    desk.raise_event("abnormal_motion", space="generator_room", camera="cam-gr-1", confidence=0.7)   # WARNING
    desk.raise_event("smoke", space="berth", camera="cam-berth-1", confidence=0.95)          # ALARM, newer
    assert [i["space"] for i in desk.alerts.incidents()["incidents"]] == ["berth", "engine_room", "generator_room"]
    desk.alerts.acknowledge_incident("berth", "captain")
    out = desk.alerts.incidents()
    assert [i["space"] for i in out["incidents"]] == ["engine_room", "generator_room", "berth"]
    assert out["state"] == "alarm"                       # acknowledging does not make the boat normal


def test_camera_and_sensor_faults_are_faults_not_incidents(desk):
    lost = desk.raise_event("camera_loss", camera="cam-er-1", origin="camera_health", confidence=1.0)
    desk.raise_event("camera_dark", space="berth", camera="cam-berth-1", origin="camera_health", confidence=1.0)
    desk.raise_event("sensor_fault", sensor_id="er-bilge", confidence=1.0)
    desk.raise_event("security", sensor_id="governor", origin="security", confidence=1.0, note="forged")
    out = desk.alerts.incidents()
    assert out["state"] == "normal" and out["incidents"] == []
    texts = {f["hazard"]: f["text"] for f in out["faults"]}
    assert texts == {"camera_loss": "Forward camera has no picture.", "camera_dark": "Berth camera picture is too dark.",
                     "sensor_fault": "Bilge level is not giving a usable reading.",
                     "security": "A request for the engine room failed its evidence check. Nothing was done because of it."}
    one = next(f for f in out["faults"] if f["alert_id"] == lost["id"])
    assert one["since_ts"] == pytest.approx(lost["start_ts"]) and one["acknowledged"] is False
    desk.alerts.acknowledge(lost["id"], "engineer")
    assert next(f for f in desk.alerts.incidents()["faults"] if f["alert_id"] == lost["id"])["acknowledged"] is True


def test_faults_that_are_not_alerts_are_listed_too(desk):
    desk.alerts.other_faults = lambda: [{"alert_id": None, "text": "Engine sensors are not reporting.", "since_ts": 5.0,
                                         "acknowledged": False}]
    out = desk.alerts.incidents()
    assert out["state"] == "normal" and [f["text"] for f in out["faults"]] == ["Engine sensors are not reporting."]


def test_acknowledging_an_incident_acknowledges_every_member_through_the_alert_path(desk):
    a = desk.raise_event("fire", camera="cam-er-1")
    b = desk.raise_event("smoke", sensor_id="er-smoke", confidence=1.0)
    desk.alerts.acknowledge(b["id"], "second")                       # one member was already acknowledged
    desk.clock.advance(5)
    inc = desk.alerts.acknowledge_incident("engine_room", "engineer", note="on my way")
    assert inc["acknowledged"] is True and inc["ack_by"] == "engineer" and inc["ack_by_name"] == "Chief engineer"
    assert inc["ack_ts"] == pytest.approx(desk.now)
    assert {desk.alerts.get(x["id"])["status"] for x in (a, b)} == {"acknowledged"}
    assert desk.alerts.get(b["id"])["ack_by"] == "second"            # not overwritten
    with desk.db.read() as s:
        audit = [(r.actor, r.verb, r.target) for r in s.query(Audit).order_by(Audit.id)]
    assert ("engineer", "acknowledged", a["id"]) in audit            # the same audit row as a single acknowledge
    updates = [p for t, p in desk.messages if t == "alerts/updated" and p["change"] == {"status": "acknowledged"}]
    assert {p["id"] for p in updates} == {a["id"], b["id"]}
    assert desk.alerts.acknowledge_incident("engine_room", "engineer")["acknowledged"] is True   # twice is harmless
    c = desk.raise_event("overheating", sensor_id="er-air-temp", confidence=1.0)          # something new joins
    assert desk.alerts.incident("engine_room")["acknowledged"] is False
    assert c["id"] in desk.alerts.incident("engine_room")["alert_ids"]
    with pytest.raises(AlertError) as err:
        desk.alerts.acknowledge_incident("berth", "engineer")
    assert err.value.status == 404


def test_the_incident_points_at_the_evidence_files_the_evidence_route_serves(desk):
    sensor = desk.raise_event("smoke", sensor_id="er-smoke", confidence=1.0)
    fire = desk.raise_event("fire", camera="cam-er-1")
    desk.bus.publish("evidence/ready", {"alert_id": fire["id"], "event_id": fire["event_id"], "kind": "snapshot",
                                        "evidence": {"snapshot": {"file": f"{fire['id']}_snapshot.jpg", "sha256": "0" * 64}}})
    ev = desk.alerts.incident("engine_room")["evidence"]
    assert ev == {"snapshot_url": f"/api/evidence/{fire['id']}_snapshot.jpg", "clip_url": None, "alert_id": fire["id"]}
    desk.bus.publish("evidence/ready", {"alert_id": fire["id"], "event_id": fire["event_id"], "kind": "clip",
                                        "evidence": {"clip": {"file": f"{fire['id']}_clip.mp4", "sha256": "0" * 64}}})
    assert desk.alerts.incident("engine_room")["evidence"]["clip_url"] == f"/api/evidence/{fire['id']}_clip.mp4"
    assert sensor["id"] in desk.alerts.incident("engine_room")["alert_ids"]


def test_an_alert_that_is_not_saved_yet_is_still_in_its_incident(desk):
    desk.db.fail_writes = True
    desk.raise_event = None
    desk.clock.advance(1.0)
    desk.bus.publish("events/confirmed", {
        "id": "evt_unsaved", "hazard": "fire", "space": "engine_room", "camera": "cam-er-1", "sensor_id": "cam-er-1",
        "origin": "vision", "start_ts": r3(desk.now), "ts": r3(desk.now), "peak_confidence": 0.95, "mode": "hysteresis"})
    out = desk.alerts.incidents()
    assert out["state"] == "alarm" and out["incidents"][0]["headline"] == "Fire in the engine room"
    desk.db.fail_writes = False


# ---- reset and start-up: the screen goes back to NORMAL ------------------------------------------------------------
def test_reset_closes_demo_alerts_as_tests_and_keeps_live_ones_when_asked(desk):
    rec = desk.raise_event("fire", camera="cam-er-1")                                  # recording
    sim = desk.raise_event("smoke", sensor_id="er-smoke", confidence=1.0)              # simulated engine
    live = desk.raise_event("smoke", space="berth", camera="cam-berth-1")              # a live camera
    desk.alerts.acknowledge(sim["id"], "engineer")
    desk.clock.advance(3)
    closed = desk.alerts.close_open("system:reset", "Closed by the demo reset.", keep_live=True)
    assert set(closed) == {rec["id"], sim["id"]}
    for a in (rec, sim):
        now = desk.alerts.get(a["id"])
        assert (now["status"], now["disposition"], now["resolved_by"]) == ("resolved", "test", "system:reset")
        assert now["resolved_ts"] == pytest.approx(desk.now)
    assert desk.alerts.get(live["id"])["status"] == "active"
    assert [i["space"] for i in desk.alerts.incidents()["incidents"]] == ["berth"]
    with desk.db.read() as s:
        assert s.query(Audit).filter(Audit.actor == "system:reset", Audit.verb == "resolved").count() == 2
    assert {p["id"] for t, p in desk.messages if t == "alerts/updated" and p["change"] == {"status": "resolved"}} == set(closed)
    # demo mode: everything goes
    assert desk.alerts.close_open("system:reset", "Closed by the demo reset.") == [live["id"]]
    assert desk.alerts.incidents()["state"] == "normal"
    # and a fire after the reset is a new, visible alert
    again = desk.raise_event("fire", camera="cam-er-1")
    assert again["id"] != rec["id"] and again["status"] == "active"


def test_a_reset_that_cannot_be_stored_is_done_as_soon_as_storage_is_back(desk):
    a = desk.raise_event("fire", camera="cam-er-1")
    desk.db.fail_writes = True
    assert desk.alerts.close_open("system:reset", "Closed by the demo reset.") == []
    desk.db.fail_writes = False
    later = desk.raise_event("smoke", sensor_id="er-smoke", confidence=1.0)             # raised after the reset
    desk.alerts.tick()
    assert desk.alerts.get(a["id"])["status"] == "resolved"
    assert desk.alerts.get(later["id"])["status"] == "active"                          # the late close does not take it


def test_the_engine_model_is_normal_again_right_after_a_reset_and_raises_nothing_new(world):
    from eris_monitor.registry import provision
    from eris_monitor.telemetry.service import TelemetryService
    from eris_monitor.telemetry.simulator import EngineRoomSim
    provision(VESSEL, world.registry)
    sim = EngineRoomSim(VESSEL.sensors, seed=4)
    svc = TelemetryService(world.bus, world.clock, world.keys, VESSEL.sensors, sim=sim)
    svc.commission(1800)

    def run(seconds):
        for _ in range(seconds):
            world.clock.advance(1.0)
            svc.step(1.0)
            svc.tick()

    run(120)
    sim.inject("fire", "engine_room")
    sim.inject("raw_water_blockage", magnitude=0.5, ramp_s=30)
    sim.inject("flooding", "engine_room", magnitude=0.15)
    run(150)
    raised = {p["hazard"] for t, p in world.messages if t == "events/confirmed"}
    assert {"smoke", "overheating", "leak", "telemetry_anomaly"} <= raised
    assert {s["state"] for s in svc.status()["sensors"]} & {"alarm", "unusual"}
    reset_at = world.now
    svc.restore_normal()
    run(3)
    assert sim.active() == []
    assert {s["state"] for s in svc.status()["sensors"]} == {"ok"}                 # readings read normal at once
    run(600)
    assert [p for t, p in world.messages if t == "events/confirmed" and p["ts"] > reset_at] == []
    assert svc.status()["open"] == []                                              # and the old events have closed


def test_a_reset_puts_back_what_the_sensor_models_knew_before_a_slowly_growing_fault(world):
    """A fault that grows slowly is partly learned as normal. After the reset the models are the ones from just
    before the fault, so the normal readings are not taken for a fault the other way."""
    import numpy as np
    from eris_monitor.registry import provision
    from eris_monitor.telemetry.service import TelemetryService
    from eris_monitor.telemetry.simulator import EngineRoomSim
    provision(VESSEL, world.registry)
    sim = EngineRoomSim(VESSEL.sensors, seed=1)
    svc = TelemetryService(world.bus, world.clock, world.keys, VESSEL.sensors, sim=sim)
    svc.commission(900)

    def run(seconds):
        for _ in range(seconds):
            world.clock.advance(1.0)
            svc.step(1.0)
            svc.tick()

    run(360)
    assert svc._before_fault is None                                               # nothing kept while all is well
    before = {sid: m.snapshot()[0] for sid, m in svc.monitors.items()}
    sim.inject("raw_water_blockage", magnitude=0.5, ramp_s=90)
    run(215)
    assert svc._before_fault is not None
    assert any(not np.allclose(m.model.theta, before[sid]) for sid, m in svc.monitors.items())   # it did learn
    reset_at = world.now
    svc.restore_normal()
    assert all(np.allclose(m.model.theta, before[sid]) for sid, m in svc.monitors.items())
    assert svc._before_fault is None
    run(3)
    assert {s["state"] for s in svc.status()["sensors"]} == {"ok"}
    run(300)
    assert [p for t, p in world.messages if t == "events/confirmed" and p["ts"] > reset_at] == []


def test_the_copy_from_before_a_fault_is_dropped_after_a_long_quiet_stretch(world):
    from eris_monitor.registry import provision
    from eris_monitor.telemetry.service import TelemetryService
    from eris_monitor.telemetry.simulator import EngineRoomSim
    provision(VESSEL, world.registry)
    sim = EngineRoomSim(VESSEL.sensors, seed=2)
    svc = TelemetryService(world.bus, world.clock, world.keys, VESSEL.sensors, sim=sim)
    svc.commission(300)
    svc.BEFORE_FAULT_KEEP_S = 20.0
    sim.inject("smoke", "engine_room", magnitude=0.2, ramp_s=5)
    svc.step(1.0)
    assert svc._before_fault is not None
    sim.clear()
    for _ in range(19):
        svc.step(1.0)
    assert svc._before_fault is not None
    svc.step(1.0)
    assert svc._before_fault is None


def leftover(db, alert_id, kind, age_s=1000.0, severity="high"):
    now = time.time()
    with db.write() as s:
        s.add(EventRow(id=f"evt_{alert_id}", hazard="fire", space="engine_room", camera="cam-er-1", sensor_id="cam-er-1",
                       origin="vision", start_ts=now - age_s, end_ts=None, peak_confidence=0.9, state="open", meta={}))
        s.add(AlertRow(id=alert_id, event_id=f"evt_{alert_id}", hazard="fire", severity=severity, status="active",
                       space="engine_room", camera="cam-er-1", sensor_id="cam-er-1", origin="vision", title="Fire in the engine room",
                       explanation="left over", start_ts=now - age_s, created_ts=now - age_s, updated_ts=now - age_s,
                       meta={"source": {"kind": kind, "title": None}} if kind else {}))


@pytest.mark.parametrize("demo_mode", [True, False])
def test_alarms_left_open_by_an_earlier_run_are_closed_at_start_up(tmp_path, demo_mode):
    from eris_monitor.db import Database
    from eris_monitor.runtime import Runtime
    url = f"sqlite:///{(tmp_path / 't.db').as_posix()}"
    db = Database(url)
    db.create_all()
    for alert_id, kind in (("alr_rec", "recording"), ("alr_sim", "simulated"), ("alr_live", "live"), ("alr_legacy", None)):
        leftover(db, alert_id, kind)
    db.dispose()
    rt = Runtime(Settings(var_dir=tmp_path, database_url=url, demo_mode=demo_mode, llm_enabled=False),
                 commission_s=60, with_cameras=False, with_models=False)
    escalated: list[dict] = []
    rt.bus.subscribe("alerts/escalated", lambda t, p: escalated.append(p), "test.escalated")
    rt.start()
    try:
        status = {a["id"]: a for a in rt.alerts.list()}
        kept = set() if demo_mode else {"alr_live"}
        for alert_id, a in status.items():
            if alert_id in kept:
                assert a["status"] == "active"
                continue
            assert (a["status"], a["disposition"], a["resolved_by"]) == ("resolved", "test", "system:restart"), alert_id
        assert set(status) == {"alr_rec", "alr_sim", "alr_live", "alr_legacy"}
        out = rt.alerts.incidents()
        assert out["state"] == ("normal" if demo_mode else "alarm")
        # the alarms that were closed are not announced again as "still unacknowledged after restart"
        rt.alerts._last_escalation_check = 0.0
        rt.alerts.tick()
        rt.bus.drain()
        assert {e["alert_id"] for e in escalated} == kept
        assert rt.system()["demo_mode"] is demo_mode
    finally:
        rt.stop()


# ---- the HTTP routes --------------------------------------------------------------------------------------------
def test_the_incident_routes_and_the_presenter_script(site):
    rt = site.rt
    out = site.get("/api/incidents").json()
    assert out["state"] == "normal" and out["incidents"] == [] and out["faults"] == []
    assert out["demo"] == {"mode": True, "scenario": None, "scenario_title": None, "started_ts": None}
    now = rt.clock.now()
    rt.alerts._on_event("events/confirmed", {
        "id": new_id("evt"), "hazard": "fire", "space": "engine_room", "camera": "cam-er-1", "sensor_id": "cam-er-1",
        "origin": "vision", "start_ts": r3(now), "ts": r3(now), "peak_confidence": 0.95, "mode": "hysteresis"})
    out = site.get("/api/incidents").json()
    assert out["state"] == "alarm" and out["incidents"][0]["headline"] == "Fire in the engine room"
    inc = out["incidents"][0]
    assert inc["source"]["kind"] == "recording"                      # cam-er-1 plays a recording by default
    assert inc["signals"][0]["device_name"] == "Forward camera"
    alert = site.get(f"/api/alerts/{inc['lead_alert_id']}").json()
    assert alert["source"] == inc["source"] and site.get("/api/alerts").json()[0]["source"] == inc["source"]
    # acknowledging needs the same sign-in as a single alert
    assert site.post("/api/incidents/engine_room/acknowledge", json={}).status_code == 401
    assert site.post("/api/incidents/engine_room/acknowledge", json={"token": "forged"}).status_code == 401
    token = site.post("/api/session", json={"operator": "engineer", "pin": PINS["engineer"]}).json()["token"]
    assert site.post("/api/incidents/berth/acknowledge", json={"token": token}).status_code == 404
    r = site.post("/api/incidents/engine_room/acknowledge", headers={"Authorization": f"Bearer {token}"}, json={})
    assert r.status_code == 200 and r.json()["acknowledged"] is True and r.json()["ack_by"] == "engineer"
    assert site.get(f"/api/alerts/{inc['lead_alert_id']}").json()["status"] == "acknowledged"
    # the demo list still works, and the script only names scenarios that exist
    scenarios = site.get("/api/demo").json()
    assert "real_engine_fire" in scenarios and "real_ship_fire" in scenarios and "reset" in scenarios
    script = site.get("/api/demo/script").json()
    assert [s["step"] for s in script] == list(range(1, len(script) + 1))
    assert all(set(s) == {"step", "scenario", "title", "say", "expect"} for s in script)
    assert script[0]["scenario"] is None and script[-1]["scenario"] == "reset"
    names = [s["scenario"] for s in script]
    for wanted in ("overheat", "leak", "hot_work", "real_engine_fire", "real_false_alarm"):
        assert wanted in names
    assert set(names) - {None} <= set(scenarios)
    # reset through the API closes the alarm as a test
    assert site.post("/api/demo/reset", json={}).status_code == 401
    assert site.post("/api/demo/reset", json={"token": token}).status_code == 200
    assert site.get("/api/incidents").json()["state"] == "normal"
    summary = site.get("/api/control-room/summary").json()
    snapshots = [a for a in summary["alerts"] if a["id"] == inc["lead_alert_id"]]
    assert len(snapshots) == 1
    assert snapshots[0]["status"] == "resolved" and snapshots[0]["ack_ts"] and snapshots[0]["resolved_ts"]
    closed = site.get(f"/api/alerts/{inc['lead_alert_id']}").json()
    assert (closed["status"], closed["disposition"], closed["resolved_by"]) == ("resolved", "test", "system:reset")


# ---- review fixes: naming, "still being detected", faults that have cleared, a rerun after reset ------------------
def close_event(desk, alert, note=None):
    desk.clock.advance(1.0)
    desk.bus.publish("events/closed", {"event_id": alert["event_id"], "ts": r3(desk.now), "end_ts": r3(desk.now),
                                       "camera": alert["camera"], "space": alert["space"], "hazard": alert["hazard"],
                                       "peak_confidence": alert["peak_confidence"], "duration_s": 1.0, "note": note})
    return r3(desk.now)


def test_a_fire_names_the_incident_even_when_the_smoke_alert_is_the_more_severe_of_two_alarms(desk):
    fire = desk.raise_event("fire", camera="cam-er-1", confidence=0.80)       # high
    smoke = desk.raise_event("smoke", camera="cam-er-1", confidence=0.95)     # critical: both are ALARM
    assert (fire["severity"], smoke["severity"]) == ("high", "critical")
    inc = desk.alerts.incidents()["incidents"][0]
    assert (inc["level"], inc["hazard"], inc["headline"]) == ("ALARM", "fire", "Fire in the engine room")
    assert inc["lead_alert_id"] == fire["id"]
    assert inc["steps"] == load_alarm_policy()["templates"]["fire"]["actions"]
    assert [(s["device_id"], s["finding"]) for s in inc["signals"]] == [("cam-er-1", "sees flame")]
    # level still comes first: a WARNING fire does not take the name from an ALARM smoke
    desk.raise_event("smoke", space="berth", camera="cam-berth-1", confidence=0.95)
    low_fire = desk.raise_event("fire", space="berth", camera="cam-berth-1", confidence=0.80)
    with desk.db.write() as s:
        s.get(AlertRow, low_fire["id"]).severity = "medium"
    berth = desk.alerts.incident("berth")
    assert (berth["level"], berth["hazard"]) == ("ALARM", "smoke")


def test_an_incident_says_whether_it_is_still_being_detected(desk):
    fire = desk.raise_event("fire", camera="cam-er-1")
    smoke = desk.raise_event("smoke", sensor_id="er-smoke", confidence=1.0)
    inc = desk.alerts.incident("engine_room")
    assert inc["present"] is True and inc["cleared_ts"] is None
    assert [(s["present"], s["cleared_ts"]) for s in inc["signals"]] == [(True, None), (True, None)]
    ended = close_event(desk, fire)
    inc = desk.alerts.incident("engine_room")
    cam = next(s for s in inc["signals"] if s["device_id"] == "cam-er-1")
    assert (cam["present"], cam["cleared_ts"], cam["finding"], cam["finding_past"]) == (False, ended, "sees flame", "saw flame")
    assert inc["present"] is True and inc["cleared_ts"] is None            # the smoke detector still reports it
    later = close_event(desk, smoke)
    inc = desk.alerts.incident("engine_room")
    assert inc["present"] is False and inc["cleared_ts"] == later and inc["level"] == "ALARM"   # still open, no longer seen
    det = next(s for s in inc["signals"] if s["device_id"] == "er-smoke")
    assert det["finding_past"] == "read above its alarm limit"
    # seen again: the same open alert is re-armed and counts as present again
    desk.clock.advance(200)
    desk.bus.publish("events/confirmed", {
        "id": new_id("evt"), "type": "event.confirmed", "source": "test", "ts": r3(desk.now), "schema_version": "1.0",
        "hazard": "fire", "space": "engine_room", "camera": "cam-er-1", "sensor_id": "cam-er-1", "origin": "vision",
        "start_ts": r3(desk.now), "peak_confidence": 0.9, "mode": "hysteresis", "detectors": ["test"]})
    inc = desk.alerts.incident("engine_room")
    assert desk.alerts.get(fire["id"])["recurrences"] == 1 and inc["present"] is True
    assert next(s for s in inc["signals"] if s["device_id"] == "cam-er-1")["present"] is True


def test_an_alert_that_is_still_detected_is_closed_only_with_a_reason(desk):
    fire = desk.raise_event("fire", camera="cam-er-1")
    for note in (None, "", "   "):
        with pytest.raises(AlertError) as err:
            desk.alerts.resolve(fire["id"], "engineer", "false_alarm", note)
        assert err.value.status == 409 and "still being detected" in str(err.value)
    assert desk.alerts.get(fire["id"])["status"] == "active"
    done = desk.alerts.resolve(fire["id"], "engineer", "false_alarm", "sunlight on the exhaust lagging")
    assert (done["status"], done["disposition"], done["note"]) == ("resolved", "false_alarm", "sunlight on the exhaust lagging")
    # once the camera no longer sees it, no reason is asked for
    smoke = desk.raise_event("smoke", camera="cam-er-1")
    close_event(desk, smoke)
    assert desk.alerts.resolve(smoke["id"], "engineer", "confirmed")["status"] == "resolved"
    # a failed evidence check is an occurrence, not a condition: nothing is "still detected"
    forged = desk.raise_event("security", sensor_id="governor", origin="security", confidence=1.0, note="forged")
    assert desk.alerts.resolve(forged["id"], "captain", "confirmed")["status"] == "resolved"


def test_a_fault_that_has_cleared_is_said_in_the_past_and_closes_once_someone_has_seen_it(desk):
    lost = desk.raise_event("camera_loss", camera="cam-er-1", origin="camera_health", confidence=1.0)
    dark = desk.raise_event("camera_dark", space="berth", camera="cam-berth-1", origin="camera_health", confidence=1.0)
    one = next(f for f in desk.alerts.incidents()["faults"] if f["alert_id"] == lost["id"])
    assert (one["text"], one["cleared_ts"], one["one_off"]) == ("Forward camera has no picture.", None, False)
    # nobody has acknowledged it: it stays listed, in the past tense, with the time it cleared
    back = close_event(desk, lost, "picture restored")
    one = next(f for f in desk.alerts.incidents()["faults"] if f["alert_id"] == lost["id"])
    assert (one["text"], one["cleared_ts"], one["acknowledged"]) == ("Forward camera had no picture.", back, False)
    assert desk.alerts.get(lost["id"])["status"] == "active"
    assert desk.alerts.resolve(lost["id"], "engineer", "confirmed")["status"] == "resolved"     # no reason needed now
    # somebody has acknowledged it: it closes itself when the picture is back
    desk.alerts.acknowledge(dark["id"], "engineer")
    close_event(desk, dark, "picture restored")
    now = desk.alerts.get(dark["id"])
    assert (now["status"], now["resolved_by"], now["disposition"], now["note"]) == ("resolved", "system:cleared", "confirmed", "picture restored")
    assert desk.alerts.incidents()["faults"] == []
    with desk.db.read() as s:
        assert s.query(Audit).filter(Audit.actor == "system:cleared", Audit.verb == "resolved").count() == 1
    # a hazard is never closed by the system, acknowledged or not
    fire = desk.raise_event("fire", camera="cam-er-1")
    desk.alerts.acknowledge(fire["id"], "engineer")
    close_event(desk, fire)
    assert desk.alerts.get(fire["id"])["status"] == "acknowledged"


def test_a_scenario_started_again_soon_after_a_reset_raises_its_early_warning_again(world):
    from eris_monitor.registry import provision
    from eris_monitor.telemetry.service import TelemetryService
    from eris_monitor.telemetry.simulator import EngineRoomSim
    provision(VESSEL, world.registry)
    sim = EngineRoomSim(VESSEL.sensors, seed=4)
    svc = TelemetryService(world.bus, world.clock, world.keys, VESSEL.sensors, sim=sim)
    svc.commission(1800)

    def run(seconds):
        for _ in range(seconds):
            world.clock.advance(1.0)
            svc.step(1.0)
            svc.tick()

    def confirmed(since):
        return [p for t, p in world.messages if t == "events/confirmed" and p["ts"] > since]

    run(120)
    sim.inject("raw_water_blockage", magnitude=0.5, ramp_s=90)
    run(100)
    first = confirmed(0)
    assert any(p["hazard"] == "telemetry_anomaly" for p in first)
    still_open = {t["event_id"] for t in svc.status()["open"]}
    assert still_open
    reset_at = world.now
    svc.restore_normal()
    assert svc.status()["open"] == []                                   # closed by the reset, not left to time out
    closed = {p["event_id"] for t, p in world.messages if t == "events/closed" and p["note"] == "demo reset"}
    assert closed == still_open
    run(10)
    assert confirmed(reset_at) == []                                    # normal readings raise nothing
    again_at = world.now
    sim.inject("raw_water_blockage", magnitude=0.5, ramp_s=90)
    run(30)
    again = confirmed(again_at)
    assert any(p["hazard"] == "telemetry_anomaly" for p in again)       # the early warning comes again
    assert {p["sensor_id"] for p in again} & {p["sensor_id"] for p in first if p["hazard"] == "telemetry_anomaly"}


def test_a_demo_reset_ends_the_open_camera_events(site):
    rt = site.rt
    from eris_monitor.events.processor import Track
    t = rt.events.tracks.setdefault(("cam-er-1", "fire"), Track())
    t.state, t.event_id, t.start_ts, t.last_ts, t.peak = "active", "evt_reset_probe", rt.clock.now() - 5, rt.clock.now() - 1, 0.9
    seen = []
    rt.bus.subscribe("events/closed", lambda topic, p: seen.append(p), "test.reset.closed")
    try:
        token = site.post("/api/session", json={"operator": "engineer", "pin": PINS["engineer"]}).json()["token"]
        assert site.post("/api/demo/reset", json={"token": token}).status_code == 200
        deadline = time.time() + 5
        while not seen and time.time() < deadline:
            time.sleep(0.05)
        assert [(p["event_id"], p["note"]) for p in seen] == [("evt_reset_probe", "demo reset")]
        assert rt.events.tracks == {}
    finally:
        rt.bus.unsubscribe("test.reset.closed")


def test_a_recording_scenario_is_no_longer_running_once_its_clip_has_ended(site):
    rt = site.rt

    class Cams:
        cameras = {"cam-er-1": object()}
        default = False

        def is_default(self, cam):
            return self.default

        def status(self):
            return {"cameras": []}

    rt.perception = Cams()
    try:
        rt.active_scenario = {"name": "real_false_alarm", "title": "Recording: fire-coloured objects, no fire", "started_ts": 1.0}
        assert site.get("/api/incidents").json()["demo"]["scenario"] == "real_false_alarm"      # the clip is playing
        rt.perception.default = True                                                               # it ended
        assert site.get("/api/incidents").json()["demo"] == {"mode": True, "scenario": None, "scenario_title": None,
                                                             "started_ts": None}
        assert rt.active_scenario is None
        # a drawn scenario has no end of its own: it runs until reset
        rt.active_scenario = {"name": "fire", "title": "Fire in the engine room (computer-drawn)", "started_ts": 1.0}
        assert site.get("/api/incidents").json()["demo"]["scenario"] == "fire"
    finally:
        rt.perception, rt.active_scenario = None, None


def test_the_pending_list_names_who_may_approve(site):
    out = site.get("/api/governor/actions").json()
    assert out["approver_roles"] == site.rt.policy["approver_roles"]
    assert {"chief_engineer", "captain"} == set(out["approver_roles"]["critical"])
