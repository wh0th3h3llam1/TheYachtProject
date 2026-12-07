"""Telemetry on the engine-room model: quiet when normal, early when something develops.

The model is a stand-in for a vessel (see telemetry/simulator.py); these tests pin down the
behaviour of the detectors on it, not their accuracy on a real engine.
"""
import functools

import pytest

from eris_monitor.governor.engine import supports
from eris_monitor.registry import load_vessel, provision
from eris_monitor.telemetry.service import TelemetryService, load_telemetry_policy
from eris_monitor.telemetry.simulator import EngineRoomSim
from eris_monitor.config import ROOT

VESSEL = load_vessel(ROOT / "config" / "vessel.yaml")


def make(world, seed=1, commission_s=3600):
    provision(VESSEL, world.registry)
    sim = EngineRoomSim(VESSEL.sensors, seed=seed)
    svc = TelemetryService(world.bus, world.clock, world.keys, VESSEL.sensors, sim=sim)
    svc.commission(commission_s)
    return svc, sim


def run(world, svc, seconds):
    for _ in range(int(seconds)):
        world.clock.advance(1.0)
        svc.step(1.0)
        svc.tick()


def events(world, hazard=None, origin="telemetry"):
    return [p for t, p in world.messages if t == "events/confirmed" and p["origin"] == origin
            and (hazard is None or p["hazard"] == hazard)]


def test_an_hour_of_normal_running_with_load_changes_raises_nothing(world):
    svc, sim = make(world, seed=2)
    run(world, svc, 3600)
    assert events(world) == []
    assert svc.counts["samples"] > 30000


def test_a_blocked_strainer_is_flagged_as_unusual_before_the_coolant_reaches_its_limit(world):
    svc, sim = make(world, seed=3)
    sim.set_load(0.6)
    run(world, svc, 120)
    t0 = world.now
    sim.inject("raw_water_blockage", magnitude=0.45, ramp_s=120)
    run(world, svc, 900)
    early = events(world, "telemetry_anomaly")
    limit = events(world, "overheating")
    assert early, "no early warning"
    assert limit, "the coolant limit was never reached"
    assert early[0]["ts"] < limit[0]["ts"]
    print(f"early warning {early[0]['ts'] - t0:.0f} s, limit alarm {limit[0]['ts'] - t0:.0f} s after the fault began")


def test_every_limit_alarm_is_backed_by_a_reading_the_governor_accepts(world):
    svc, sim = make(world, seed=4)
    sim.set_load(0.6)
    run(world, svc, 60)
    sim.inject("raw_water_blockage", magnitude=0.6, ramp_s=30)
    run(world, svc, 600)
    reg = world.registry.snapshot()
    alarms = [e for e in events(world) if e["hazard"] != "telemetry_anomaly"]
    assert alarms
    for ev in alarms:
        st = ev["statements"][-1]
        ok, why, _ = supports(world.policy, ev["hazard"], reg[st["sensor_id"]]["sensor_type"], st)
        assert ok, why


def test_alarm_limits_and_witness_rules_agree():
    """A value at an alarm limit is always a witness of the hazard that limit raises."""
    from eris_monitor.governor import load_policy

    gov, tel = load_policy(), load_telemetry_policy()
    types = {s["quantity"]: s["sensor_type"] for s in VESSEL.sensors}
    for quantity, lim in tel["alarm_limits"].items():
        value = lim.get("above", lim.get("below"))
        st = {"type": "statement.sample", "quantity": quantity, "value": value, "unit": "", "baseline": None}
        ok, why, _ = supports(gov, lim["hazard"], types[quantity], st)
        assert ok, f"{quantity}: {why}"


@pytest.mark.parametrize("kind, hazard", [("stuck", "sensor_fault"), ("dropout", "sensor_fault")])
def test_a_sensor_that_stops_changing_or_stops_talking_is_a_sensor_fault(world, kind, hazard):
    svc, sim = make(world, seed=5)
    sim.inject(kind, target="er-coolant-temp")
    run(world, svc, 240)
    (ev,) = events(world, hazard)
    assert ev["sensor_id"] == "er-coolant-temp"


def test_reducing_load_through_the_actuator_cools_the_engine(world):
    svc, sim = make(world, seed=6, commission_s=600)
    sim.set_load(0.8)
    sim.inject("raw_water_blockage", magnitude=0.55, ramp_s=30)
    run(world, svc, 400)
    hot = sim.truth("er-coolant-temp")
    sim.command("reduce_engine_load", "engine_room")
    run(world, svc, 400)
    assert sim.truth("er-coolant-temp") < hot - 5


def test_a_fire_heats_the_air_and_trips_the_smoke_detector(world):
    svc, sim = make(world, seed=7, commission_s=600)
    sim.inject("fire", target="engine_room")
    run(world, svc, 120)
    assert events(world, "smoke")


def test_a_silent_gateway_is_reported_to_the_governor(world):
    svc, sim = make(world, seed=8, commission_s=300)
    run(world, svc, 10)
    assert svc.telemetry_ok()
    svc.paused = True
    run(world, svc, 10)
    assert not svc.telemetry_ok()
