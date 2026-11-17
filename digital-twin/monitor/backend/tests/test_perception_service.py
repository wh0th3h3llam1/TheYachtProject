"""A synthetic camera through the whole alarm path: frames, signed detections, event, alert.

No threads and no wall clock: the test plays the camera frame by frame on the simulated
clock, 15 frames a second in and every third one analysed, as the service does when live.
"""
import json

import numpy as np
import pytest

from eris_monitor.alerts import load_alarm_policy
from eris_monitor.alerts.service import AlertService
from eris_monitor.config import Settings
from eris_monitor.events import EventProcessor
from eris_monitor.graph.builder import ProvenanceService
from eris_monitor.perception import MemoryFrameBuffer, PerceptionService, load_models
from eris_monitor.perception.analyzer import SIM_PERSON_DETECTOR
from eris_monitor.registry import Vessel
from eris_monitor.signing import verify

CAM = "cam-er-1"


@pytest.fixture()
def rig(world):
    policy = load_alarm_policy()
    world.events = EventProcessor(world.bus, policy)
    world.alerts = AlertService(world.bus, world.db, world.clock, policy, registry=world.registry)
    world.prov = ProvenanceService(world.bus, world.graph, world.registry, world.clock, world.policy)
    for svc in (world.prov, world.events, world.alerts):
        svc.start()
    vessel = Vessel(spaces=[{"id": "engine_room", "name": "Engine room", "attended": True}])
    world.perception = PerceptionService(world.bus, world.clock, world.keys, vessel, Settings(), MemoryFrameBuffer(60))
    world.perception.add_camera({"id": CAM, "space": "engine_room", "sensor_type": "camera", "source": {"type": "synthetic", "seed": 7}})
    world.frames = 0

    def play(seconds: float) -> None:
        """Every camera the service has is played: one that is left out would rightly be reported as lost."""
        for _ in range(int(round(seconds * 15))):
            world.clock.advance(1 / 15)
            world.frames += 1
            for cam_id, cam in world.perception.cameras.items():
                ok, frame = cam.source.read()
                if ok and world.frames % 3 == 0:
                    world.perception.process_frame(cam_id, frame, world.now, meta=cam.source.meta())
            if world.frames % 15 == 0:
                world.perception.tick(world.now)
                world.events.tick(world.now)

    world.play = play
    world.control = lambda cmd, cam=CAM, **kw: world.perception.control(cam, {"cmd": cmd, **kw})
    return world


def sent(world, topic: str) -> list[dict]:
    return [p for t, p in world.messages if t == topic]


def alerts(world, hazard: str) -> list[dict]:
    return [a for a in world.alerts.list() if a["hazard"] == hazard]


def test_smoke_in_view_becomes_one_alert_built_from_signed_statements(rig):
    rig.play(2)
    assert rig.alerts.list() == []
    started = rig.now
    rig.control("effect", kind="smoke")
    rig.play(8)
    (alert,) = alerts(rig, "smoke")
    assert alert["camera"] == CAM and alert["space"] == "engine_room" and alert["status"] == "active"
    (event,) = [e for e in sent(rig, "events/confirmed") if e["hazard"] == "smoke"]
    assert event["ts"] - started < 3.0                       # alarm latency on this scene, in scene time
    assert event["detectors"] == ["rules.smoke"]             # no trained model is loaded in this rig
    # Every statement the camera published carries a signature that checks against its key...
    public = rig.keys.get(CAM).public_b64
    statements = [s for m in sent(rig, f"perception/{CAM}/detections") for s in m["statements"]]
    assert len(statements) > 20 and all(verify(public, s) for s in statements)
    # ...and a statement that is altered afterwards no longer does.
    forged = {**statements[-1], "confidence": 0.01}
    assert not verify(public, forged)
    # The frames around the alarm are in the ring buffer for the evidence clip.
    assert len(rig.perception.buffer.window(CAM, started - 2, rig.now)) > 30
    json.dumps(rig.perception.status())                      # the status the API serves is plain JSON


def test_a_person_working_with_a_torch_does_not_raise_a_fire_alert(rig):
    rig.play(2)
    rig.events.declare_hot_work("engine_room", until=1e12, by="engineer")
    rig.control("effect", kind="hot_work")
    rig.play(10)
    assert alerts(rig, "fire") == [] and [e for e in sent(rig, "events/confirmed") if e["hazard"] == "fire"] == []
    assert rig.events.suppressed_hot_work > 20               # the flame was seen, and set aside frame after frame
    seen = [s for m in sent(rig, f"perception/{CAM}/detections") for s in m["statements"]]
    assert any(s["cls"] == "fire" and s["confidence"] >= 0.45 for s in seen)
    assert {s["detector"] for s in seen if s["cls"] == "person"} == {SIM_PERSON_DETECTOR}
    assert rig.perception.status()["cameras"][0]["person_present"] is True


def test_the_same_small_flame_with_nobody_near_it_is_a_fire(rig):
    rig.play(2)
    rig.control("effect", kind="fire", params={"base": [205, 262], "size": 46})
    rig.play(6)
    assert len(alerts(rig, "fire")) == 1


def test_a_fire_that_outgrows_the_torch_is_not_excused_by_the_person_next_to_it(rig):
    rig.play(2)
    rig.events.declare_hot_work("engine_room", until=1e12, by="engineer")
    rig.control("effect", kind="hot_work")
    rig.play(4)
    assert alerts(rig, "fire") == []
    rig.control("effect", kind="fire", params={"base": [240, 300], "size": 130})
    rig.play(6)
    assert len(alerts(rig, "fire")) == 1


def test_someone_in_a_space_marked_unattended_is_reported(rig):
    rig.control("attended", value=False)
    rig.play(2)
    rig.control("effect", kind="person")
    rig.play(8)
    (event,) = [e for e in sent(rig, "events/confirmed") if e["hazard"] == "abnormal_motion"]
    assert event["statements"][0]["note"] == "person in view"


def test_the_same_person_in_an_attended_space_is_not(rig):
    rig.play(2)
    rig.control("effect", kind="person")
    rig.play(8)
    assert sent(rig, "events/confirmed") == [] and rig.alerts.list() == []


def test_a_thermal_camera_reports_a_hot_spot_and_the_colour_camera_beside_it_stays_quiet(rig):
    rig.perception.add_camera({"id": "cam-er-3-ir", "space": "engine_room", "sensor_type": "thermal_camera",
                               "source": {"type": "synthetic", "seed": 9}})
    rig.play(2)
    rig.control("effect", cam="cam-er-3-ir", kind="overheating")
    rig.play(12)
    (alert,) = rig.alerts.list()
    assert alert["hazard"] == "overheating" and alert["camera"] == "cam-er-3-ir"


@pytest.mark.parametrize("fault, hazard, state, after_s", [("cut", "camera_loss", "lost", 7), ("freeze", "camera_frozen", "frozen", 10),
                                                            ("dark", "camera_dark", "dark", 7)])
def test_a_blinded_camera_is_an_alarm_and_ends_when_the_picture_is_back(rig, fault, hazard, state, after_s):
    rig.play(2)
    rig.control("fault", fault=fault)
    rig.play(after_s)
    (event,) = [e for e in sent(rig, "events/confirmed") if e["hazard"] == hazard]
    assert event["origin"] == "camera_health" and event["camera"] == CAM
    assert len(alerts(rig, hazard)) == 1
    status = sent(rig, f"health/camera/{CAM}")[-1]
    assert status["state"] == state and status["fault"] == fault
    assert sent(rig, "health/heartbeat/perception")[-1]["status"] == "degraded"
    rig.control("clear")
    rig.play(3)
    (closed,) = [c for c in sent(rig, "events/closed") if c["event_id"] == event["id"]]
    assert closed["note"] == "picture restored"
    assert sent(rig, f"health/camera/{CAM}")[-1]["state"] == "ok"
    assert sent(rig, "health/heartbeat/perception")[-1]["status"] == "ok"


def test_controls_reject_what_they_do_not_know(rig):
    with pytest.raises(ValueError):
        rig.control("explode")
    with pytest.raises(ValueError):
        rig.control("fault", fault="melt")
    with pytest.raises(ValueError):
        rig.control("effect", kind="dragon")


def test_missing_or_broken_model_files_leave_the_rule_detectors_running(tmp_path):
    assert load_models(tmp_path).info() == {"detector": None, "person": None, "verifier": None}
    weights = tmp_path / "weights"
    weights.mkdir()
    (weights / "broken.onnx").write_bytes(b"this is not a model")
    (weights / "yolo11n-coco.onnx").write_bytes(b"neither is this")
    (tmp_path / "registry.json").write_text(json.dumps({"models": [], "active": {"detector": "broken", "verifier": "gone"}}))
    models = load_models(tmp_path)
    assert models.yolo is None and models.person is None and models.verifier is None


def test_a_frame_from_a_file_or_live_camera_is_never_given_simulated_people(rig):
    cam = rig.perception.cameras[CAM]
    frame = np.full((360, 640, 3), 60, np.uint8)
    for i in range(8):
        rig.clock.advance(0.2)
        msg = rig.perception.process_frame(CAM, frame, rig.now)      # no meta: this is how real sources arrive
    assert msg["person_present"] is False and msg["statements"] == []
    assert cam.frames_out == 8
