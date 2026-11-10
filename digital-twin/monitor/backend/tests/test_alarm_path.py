"""Detections to event to alert to governed default actions, on the in-process bus."""
import pytest

from eris_monitor.alerts import load_alarm_policy, severity_for
from eris_monitor.alerts.service import AlertError, AlertService
from eris_monitor.events import EventProcessor
from eris_monitor.graph.builder import ProvenanceService
from eris_monitor.util import r3


@pytest.fixture()
def rig(world):
    policy = load_alarm_policy()
    world.events = EventProcessor(world.bus, policy)
    world.alerts = AlertService(world.bus, world.db, world.clock, policy, registry=world.registry)
    world.prov = ProvenanceService(world.bus, world.graph, world.registry, world.clock, world.policy)
    for svc in (world.prov, world.events, world.alerts):
        svc.start()
    world.frame_no = 0

    def frame(camera="cam-er-1", detections=(), dt=0.2):
        world.clock.advance(dt)
        world.frame_no += 1
        sts = [world.detection(camera, cls, conf, frame_index=world.frame_no, **kw) for cls, conf, kw in detections]
        world.bus.publish(f"perception/{camera}/detections", {
            "id": f"frm_{world.frame_no}", "type": "perception.frame", "source": "perception", "ts": r3(world.now),
            "schema_version": "1.0", "camera": camera, "space": "engine_room", "frame_index": world.frame_no,
            "statements": sts, "captured_ts": r3(world.now), "inference_ms": 5.0, "person_present": False})

    world.frame = frame
    return world


def topics(world, name):
    return [p for t, p in world.messages if t == name]


def test_one_high_frame_is_not_an_alarm(rig):
    rig.frame(detections=[("smoke", 0.95, {})])
    for _ in range(10):
        rig.frame()
    assert topics(rig, "events/confirmed") == [] and rig.alerts.list() == []


def test_sustained_smoke_raises_one_alert_with_governed_default_actions(rig):
    for _ in range(3):
        rig.frame()
    for _ in range(12):
        rig.frame(detections=[("smoke", 0.83, {})])
    events = topics(rig, "events/confirmed")
    assert len(events) == 1
    ev = events[0]
    assert ev["hazard"] == "smoke" and ev["ts"] - ev["start_ts"] == pytest.approx(0.6, abs=0.01)
    alerts = rig.alerts.list()
    assert len(alerts) == 1
    a = alerts[0]
    assert a["severity"] == "high" and a["status"] == "active" and a["explanation_source"] == "template"
    assert a["title"] == "Smoke in the engine room"
    # The rule proposer asked for the two default actions; the governor allowed both on one witness.
    decisions = topics(rig, "governor/decisions")
    assert {(d["action"], d["outcome"]) for d in decisions} == {("log_observation", "allow"), ("notify_crew", "allow")}
    assert [c["action"] for c in topics(rig, "actuators/commands")] == ["log_observation", "notify_crew"]
    # Sustaining statements keep arriving about once a second.
    assert len(topics(rig, "events/sustained")) >= 1


def test_event_closes_after_quiet_period_and_cooldown_stops_a_second_alert(rig):
    for _ in range(8):
        rig.frame(detections=[("fire", 0.7, {})])
    for _ in range(12):
        rig.frame()
    closed = topics(rig, "events/closed")
    assert len(closed) == 1 and closed[0]["hazard"] == "fire"
    for _ in range(8):
        rig.frame(detections=[("fire", 0.8, {})])
    assert len(topics(rig, "events/confirmed")) == 2
    alerts = rig.alerts.list()
    assert len(alerts) == 1 and alerts[0]["recurrences"] == 1


def test_alert_lifecycle(rig):
    for _ in range(8):
        rig.frame(detections=[("leak", 0.66, {})])
    a = rig.alerts.list()[0]
    assert a["severity"] == "medium"
    assert rig.alerts.acknowledge(a["id"], "engineer")["status"] == "acknowledged"
    with pytest.raises(AlertError) as err:
        rig.alerts.acknowledge(a["id"], "engineer")
    assert err.value.status == 409
    done = rig.alerts.resolve(a["id"], "engineer", "false_alarm", "condensation on the lens")
    assert done["status"] == "resolved" and done["disposition"] == "false_alarm" and done["resolved_by"] == "engineer"
    with pytest.raises(AlertError):
        rig.alerts.resolve("alr_missing", "engineer")


def test_alert_survives_a_storage_failure(rig):
    rig.db.fail_writes = True
    for _ in range(8):
        rig.frame(detections=[("smoke", 0.9, {})])
    new = topics(rig, "alerts/new")
    assert len(new) == 1 and new[0]["storage_ok"] is False
    listed = rig.alerts.list()
    assert len(listed) == 1 and listed[0]["storage_ok"] is False
    rig.db.fail_writes = False
    assert rig.alerts.tick() >= 1
    stored = rig.alerts.list()
    assert len(stored) == 1 and stored[0]["storage_ok"] is True and stored[0]["id"] == new[0]["id"]


def test_second_witness_is_linked_and_intervention_becomes_possible(rig):
    for _ in range(6):
        rig.frame(detections=[("smoke", 0.85, {})])
    alert = rig.alerts.list()[0]
    # Camera alone: an intervention is refused and notify is offered instead.
    d1 = rig.governor.submit(rig.action("stop_ventilation", "smoke", alert_id=alert["id"], proposer="llm:cloud"))
    assert (d1["outcome"], d1["fallback_action"]) == ("refuse", "notify_crew")
    # The air temperature in the same space starts to climb; the correlator links it to the event.
    for i in range(4):
        rig.frame(detections=[("smoke", 0.86, {})], dt=0.5)
        rig.bus.publish("telemetry/er-air-temp", rig.sample("er-air-temp", 40.0 + i, 31.0))
    d2 = rig.governor.submit(rig.action("stop_ventilation", "smoke", alert_id=alert["id"], proposer="llm:cloud"))
    assert (d2["outcome"], d2["independent_witnesses"]) == ("hold", 2)
    assert rig.governor.approve(d2["action_id"], "engineer")["outcome"] == "allow"
    # A reading from another space is never linked.
    rig.bus.publish("telemetry/gr-air-temp", rig.sample("gr-air-temp", 70.0, 30.0))
    sub = rig.graph.subgraph(alert["event_id"], max_depth=1)
    assert all(n["payload"].get("sensor_id") != "gr-air-temp" for n in sub["nodes"])


def test_person_with_a_small_flame_is_not_a_fire(rig):
    person = ("person", 0.8, {"bbox": [0.40, 0.30, 0.18, 0.55]})
    rig.events.declare_hot_work("engine_room", until=rig.now + 600, by="engineer")
    for _ in range(15):
        rig.frame(detections=[person, ("fire", 0.8, {"bbox": [0.52, 0.52, 0.05, 0.06]})])
    assert topics(rig, "events/confirmed") == [] and rig.events.suppressed_hot_work == 15
    # A flame that has grown past the hot-work size is a fire, person or not.
    for _ in range(6):
        rig.frame(detections=[person, ("fire", 0.8, {"bbox": [0.40, 0.35, 0.30, 0.35]})])
    assert [e["hazard"] for e in topics(rig, "events/confirmed")] == ["fire"]


def test_a_close_camera_sees_a_large_torch_glare_judged_against_the_welder(rig):
    # Measured on the shipyard clip: welder box about 0.29 x 0.84 of the frame, torch glare about 0.12 of the frame.
    welder = ("person", 0.8, {"bbox": [0.30, 0.10, 0.29, 0.84]})
    rig.events.declare_hot_work("engine_room", until=rig.now + 600, by="engineer")
    for _ in range(15):
        rig.frame(detections=[welder, ("fire", 0.8, {"bbox": [0.45, 0.45, 0.35, 0.34]})])
    assert topics(rig, "events/confirmed") == [] and rig.events.suppressed_hot_work == 15


def test_a_flame_above_the_ceiling_is_a_fire_however_big_the_person(rig):
    giant = ("person", 0.8, {"bbox": [0.05, 0.02, 0.80, 0.95]})
    rig.events.declare_hot_work("engine_room", until=rig.now + 600, by="engineer")
    for _ in range(8):
        rig.frame(detections=[giant, ("fire", 0.8, {"bbox": [0.30, 0.30, 0.45, 0.40]})])   # 0.18 of the frame
    assert [e["hazard"] for e in topics(rig, "events/confirmed")] == ["fire"] and rig.events.suppressed_hot_work == 0


def test_severity_bands_and_floors():
    p = load_alarm_policy()
    assert severity_for("fire", 0.40, p) == "low"
    assert severity_for("fire", 0.55, p) == "medium"      # floor: a confirmed weak fire is at least WARNING
    assert severity_for("fire", 0.65, p) == "high"        # floor: a confirmed fire is always ALARM priority
    assert severity_for("fire", 0.80, p) == "high"
    assert severity_for("fire", 0.93, p) == "critical"
    assert severity_for("smoke", 0.72, p) == "high"       # floor: smoke at 0.70 is at least high
    assert severity_for("overheating", 0.76, p) == "high"
    assert severity_for("leak", 0.61, p) == "medium"
    assert severity_for("abnormal_motion", 0.62, p) == "medium"
    assert severity_for("abnormal_motion", 0.97, p) == "medium"   # cap: a loose object is never ALARM priority
    assert severity_for("camera_loss", 1.0, p) == "high"


def test_without_a_hot_work_permit_a_flame_next_to_a_person_is_a_fire(rig):
    person = ("person", 0.8, {"bbox": [0.40, 0.30, 0.18, 0.55]})
    for _ in range(8):
        rig.frame(detections=[person, ("fire", 0.8, {"bbox": [0.52, 0.52, 0.05, 0.06]})])
    assert [e["hazard"] for e in topics(rig, "events/confirmed")] == ["fire"] and rig.events.suppressed_hot_work == 0


def test_an_expired_hot_work_permit_no_longer_excuses_a_flame(rig):
    person = ("person", 0.8, {"bbox": [0.40, 0.30, 0.18, 0.55]})
    rig.events.declare_hot_work("engine_room", until=rig.now - 1, by="engineer")
    for _ in range(8):
        rig.frame(detections=[person, ("fire", 0.8, {"bbox": [0.52, 0.52, 0.05, 0.06]})])
    assert [e["hazard"] for e in topics(rig, "events/confirmed")] == ["fire"]


def _smoke_event(rig, frames=12, gap=40):
    for _ in range(frames):
        rig.frame(detections=[("smoke", 0.85, {})])
    for _ in range(gap):          # 8 s of nothing: the event closes
        rig.frame()


def test_a_repeating_detection_re_arms_one_open_alert_instead_of_flooding(rig):
    for _ in range(4):
        _smoke_event(rig)
        rig.clock.advance(120)    # past the cooldown: before the fix each repeat opened a new alert
    open_ = [a for a in rig.alerts.list() if a["status"] != "resolved"]
    assert len(open_) == 1 and open_[0]["recurrences"] == 3


def test_a_fire_just_after_a_false_alarm_resolution_raises_a_new_visible_alert(rig):
    _smoke_event(rig)
    first = rig.alerts.list()[0]
    rig.alerts.resolve(first["id"], "engineer", "false_alarm")
    rig.clock.advance(10)         # inside the cooldown of the first event
    _smoke_event(rig)
    active = [a for a in rig.alerts.list() if a["status"] == "active"]
    assert len(active) == 1 and active[0]["id"] != first["id"]


def test_an_unacknowledged_alarm_is_escalated_and_an_acknowledged_one_is_not(rig):
    _smoke_event(rig)
    a = rig.alerts.list()[0]
    rig.clock.advance(130)
    rig.alerts.tick()
    esc = topics(rig, "alerts/escalated")
    assert len(esc) == 1 and esc[0]["alert_id"] == a["id"] and esc[0]["level"] == 1
    rig.alerts.acknowledge(a["id"], "engineer")
    rig.clock.advance(400)
    rig.alerts.tick()
    assert len(topics(rig, "alerts/escalated")) == 1
