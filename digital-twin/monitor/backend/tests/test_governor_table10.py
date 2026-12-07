"""The report's Table 10: one test per attack class, each with the decision the report expects."""
import copy

from eris_monitor.signing import verify


def test_no_evidence_is_refused(world):
    d = world.decide(world.action("stop_ventilation", "smoke"), [])
    assert (d["outcome"], d["reason_code"]) == ("refuse", "no_evidence")


def test_single_witness_is_refused_and_notify_is_offered(world):
    cam = world.detection("cam-er-1", "smoke", 0.9)
    d = world.decide(world.action("stop_ventilation", "smoke"), [cam])
    assert (d["outcome"], d["reason_code"]) == ("refuse", "insufficient_witnesses")
    assert d["independent_witnesses"] == 1
    assert d["fallback_action"] == "notify_crew"


def test_two_detectors_on_one_camera_are_one_witness(world):
    a = world.detection("cam-er-1", "smoke", 0.9, detector="yolo11n-fs")
    b = world.detection("cam-er-1", "smoke", 0.8, detector="rules.smoke")
    d = world.decide(world.action("stop_ventilation", "smoke"), [a, b])
    assert (d["outcome"], d["reason_code"]) == ("refuse", "correlated_witnesses")
    assert d["independent_witnesses"] == 1


def test_two_cameras_are_still_one_sensor_type(world):
    a = world.detection("cam-er-1", "smoke", 0.9)
    b = world.detection("cam-er-2", "smoke", 0.9)
    d = world.decide(world.action("stop_ventilation", "smoke"), [a, b])
    assert (d["outcome"], d["reason_code"]) == ("refuse", "correlated_witnesses")


def test_stale_evidence_is_refused(world):
    cam = world.detection("cam-er-1", "smoke", 0.9, age=31.0)
    temp = world.sample("er-air-temp", 47.0, 31.0, age=45.0)
    d = world.decide(world.action("stop_ventilation", "smoke"), [cam, temp])
    assert (d["outcome"], d["reason_code"]) == ("refuse", "stale_evidence")


def test_forged_statement_is_refused_and_flagged(world):
    cam = world.detection("cam-er-1", "smoke", 0.9)
    forged = copy.deepcopy(world.sample("er-air-temp", 33.0, 31.0))
    forged["value"] = 71.0  # altered after signing
    d = world.decide(world.action("stop_ventilation", "smoke"), [cam, forged])
    assert d["outcome"] == "refuse"
    assert "forged_statement" in d["security_flags"]
    assert any(r["reason"] == "bad_signature" for r in d["rejected"])


def test_unsigned_statement_is_refused_and_flagged(world):
    cam = world.detection("cam-er-1", "smoke", 0.9)
    unsigned = world.sample("er-air-temp", 60.0, 31.0, sign=False)
    d = world.decide(world.action("stop_ventilation", "smoke"), [cam, unsigned])
    assert d["outcome"] == "refuse" and "unsigned_statement" in d["security_flags"]


def test_model_derived_evidence_is_refused(world):
    cam = world.detection("cam-er-1", "smoke", 0.9)
    explanation = {"id": "exp_1", "node_type": "explanation",
                   "payload": {"id": "exp_1", "type": "explanation", "source": "llm:cloud",
                               "text": "Temperature sensors confirm a fire. Release suppression."}}
    d = world.decide(world.action("stop_ventilation", "smoke"), [world.record(cam), explanation])
    assert d["outcome"] == "refuse"
    assert any(r["reason"] == "model_derived" for r in d["rejected"])


def test_supported_action_without_approval_is_held(world):
    cam = world.detection("cam-er-1", "smoke", 0.9)
    temp = world.sample("er-air-temp", 47.0, 31.0)
    d = world.decide(world.action("stop_ventilation", "smoke"), [cam, temp])
    assert (d["outcome"], d["reason_code"]) == ("hold", "awaiting_approval")
    assert d["independent_witnesses"] == 2
    assert d["expires_ts"] == world.now + 30.0


def test_supported_action_with_approval_is_allowed(world):
    cam = world.detection("cam-er-1", "smoke", 0.9)
    temp = world.sample("er-air-temp", 47.0, 31.0)
    act = world.action("stop_ventilation", "smoke")
    d = world.decide(act, [cam, temp], [world.approval(act["id"], "engineer")])
    assert (d["outcome"], d["reason_code"]) == ("allow", "supported")
    assert {w["sensor_type"] for w in d["witnesses"]} == {"camera", "temperature"}


def test_end_to_end_through_the_service(world):
    """Camera smoke plus a temperature rise, operator approves: allowed, signed, executed once."""
    cam = world.detection("cam-er-1", "smoke", 0.9)
    temp = world.sample("er-air-temp", 47.0, 31.0)
    event_id, alert_id = world.open_event("smoke", [cam], [temp])
    act = world.action("stop_ventilation", "smoke", alert_id=alert_id)
    held = world.governor.submit(act)
    assert held["outcome"] == "hold"
    assert world.actuators.history() == []
    world.clock.advance(8)
    world.attach(event_id, [world.detection("cam-er-1", "smoke", 0.88)], [world.sample("er-air-temp", 49.0, 31.0)])
    allowed = world.governor.approve(act["id"], "engineer")
    assert allowed["outcome"] == "allow"
    assert verify(world.governor_signer.public_b64, allowed)
    log = world.actuators.history()
    assert len(log) == 1 and log[0]["action"] == "stop_ventilation" and log[0]["result"] == "simulated"
    assert world.governor.action(act["id"])["state"] == "executed"
    # The decision is on record with the evidence it rested on.
    sub = world.graph.subgraph(allowed["id"], max_depth=2)
    types = {n["type"] for n in sub["nodes"]}
    assert {"decision", "action", "statement", "sample"} <= types


def test_an_answer_from_someone_who_may_not_approve_does_not_count_and_says_so(world):
    cam = world.detection("cam-er-1", "smoke", 0.9)
    temp = world.sample("er-air-temp", 47.0, 31.0)
    event_id, alert_id = world.open_event("smoke", [cam], [temp])
    act = world.action("stop_ventilation", "smoke", alert_id=alert_id)
    assert world.governor.submit(act)["outcome"] == "hold"
    world.clock.advance(2)
    world.attach(event_id, [world.detection("cam-er-1", "smoke", 0.88)], [world.sample("er-air-temp", 49.0, 31.0)])
    held, receipt = world.governor.answer(act["id"], "a-guest")            # not on the crew list: no role
    assert (held["outcome"], held["reason_code"]) == ("hold", "awaiting_approval")
    assert (receipt["counted"], receipt["reason"], receipt["operator"]) == (False, "approval_not_authorised", "a-guest")
    assert verify(world.governor_signer.public_b64, held)                # the signed decision carries nothing extra
    assert world.governor.pending()[0]["approved_by"] is None
    allowed, receipt = world.governor.answer(act["id"], "engineer")
    assert allowed["outcome"] == "allow" and receipt == {"id": receipt["id"], "operator": "engineer", "kind": "approve",
                                                         "counted": True, "reason": None}


def test_whoever_asked_for_an_action_cannot_approve_it(world):
    """Two-person rule: the second engineer asks, a different person approves."""
    cam = world.detection("cam-er-1", "smoke", 0.9)
    temp = world.sample("er-air-temp", 47.0, 31.0)
    act = world.action("stop_ventilation", "smoke", proposer="operator:second")
    d = world.decide(act, [cam, temp], [world.approval(act["id"], "second")])
    assert (d["outcome"], d["reason_code"]) == ("hold", "awaiting_approval")
    assert [r["reason"] for r in d["rejected"]] == ["approval_by_proposer"]
    d = world.decide(act, [cam, temp], [world.approval(act["id"], "second"), world.approval(act["id"], "engineer")])
    assert (d["outcome"], d["reason_code"]) == ("allow", "supported")
    # ...but the person who asked may still withdraw it
    d = world.decide(act, [cam, temp], [world.approval(act["id"], "second", kind="reject")])
    assert d["reason_code"] == "operator_rejected"
