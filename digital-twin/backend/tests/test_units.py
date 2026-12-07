from datetime import datetime, timezone

from eris import registry
from eris.anomaly import Detector, MIN_N
from eris.rules import RuleEngine
from eris.signalk import parse_delta
from eris.transform import derive, froude
from eris.units import PA_PER_PSI, f_to_k, k_to_f

T = datetime(2026, 11, 24, 12, tzinfo=timezone.utc)


def test_registry_follows_points_yaml():
    reg = registry.load()
    assert reg["propulsion.port.egt.left"].unit == "K"
    assert reg["electrical.generators.1.acVoltsLineToLine.L3L1"].unit == "V"   # dims expanded
    assert not reg["electrical.dc.startBanks.mainPort.midpoint"].sensed      # candidate sensor
    assert reg["electrical.dc.startBanks.generators.soc"].derived
    assert registry.capacities()["tanks.fuel.day"] == 186


def test_parse_delta_quarantines_unknown_and_derived():
    delta = {"updates": [{"timestamp": "2026-11-24T12:00:00Z", "values": [
        {"path": "propulsion.port.rpm", "value": 1650},
        {"path": "steering.rudderAngle", "value": 0.05},
        {"path": "propulsion.port.bogus", "value": 1},
        {"path": "performance.rangeNm", "value": 900},
        {"path": "navigation.position", "value": {"latitude": 37.8, "longitude": -122.4}},
    ]}]}
    ok, bad = parse_delta(delta, registry.load())
    assert {r.path for r in ok} == {"propulsion.port.rpm", "hydraulics.consumers.steering.rudderAngle",
                                     "navigation.position.latitude", "navigation.position.longitude"}
    assert {b.reason for b in bad} == {"unknown path", "derived path is computed by the twin"}


def test_transform_matches_repo_numbers():
    # trim_regime.py: across LWL 77-79 ft, Fn at 9.6 kt is 0.321-0.326
    assert 0.321 <= froude(9.6) <= 0.326
    state = {"navigation.speedOverGround": 9.6 * 0.514444, "electrical.generators.1.rpm": 1800,
             "tanks.fuel.wingPort.level": 1.0, "tanks.fuel.wingStarboard.level": 1.0, "tanks.fuel.day.level": 1.0}
    out = {r.path: r.value for r in derive(state, T)}
    assert abs(out["performance.fuelBurn"] - 14.0) < 1e-6           # owner's cruise point
    assert out["tanks.fuel.totalVolume"] == 2026
    # efficiency.py: 2,026 gal / 14 gph x 9.6 kt = ~1,390 nm, ~1,250 nm with 10% reserve
    assert 1240 < out["performance.rangeNm"] < 1260


def test_bms_imbalance_from_vendored_rules():
    eng = RuleEngine()
    state = {"electrical.dc.startBanks.generators.voltage": 25.0,
             "electrical.dc.startBanks.generators.midpoint": 12.0}
    found = eng.evaluate(state, T, {"electrical.dc.startBanks.generators.voltage"})
    imb = [f for f in found if f.code == "IMBALANCE"]
    assert imb and imb[0].severity == "alarm"          # shared bank escalates (bms.py)


def test_engine_rules():
    eng = RuleEngine()
    p = "propulsion.starboard"
    state = {f"{p}.rpm": 1600, f"{p}.lubeOilPressure": 18 * PA_PER_PSI,
             f"{p}.egt.left": f_to_k(820), f"{p}.egt.right": f_to_k(1130)}
    codes = {f.code for f in eng.evaluate(state, T, set(state))}
    assert {"LUBE_OIL_LOW", "EGT_HIGH", "EGT_SPLIT"} <= codes


def test_anomaly_learns_per_regime_and_flags_drift():
    det = Detector()
    path = "propulsion.port.egt.left"
    for i in range(MIN_N + 50):
        st = {"propulsion.port.rpm": 1650, path: f_to_k(820 + (i % 7) - 3)}
        assert not det.observe(st, {path})
    hits = []
    for _ in range(6):
        hits += det.observe({"propulsion.port.rpm": 1650, path: f_to_k(900)}, {path})
    assert len(hits) == 1 and hits[0].regime == "1600-1800"
    # a different rpm band has no baseline yet, so no alarm
    assert not det.observe({"propulsion.port.rpm": 900, path: f_to_k(900)}, {path})
    assert round(k_to_f(hits[0].value)) == 900
