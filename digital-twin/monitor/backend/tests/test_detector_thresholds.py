"""A detector calibrated on separate video clips brings its own alarm thresholds."""
import json

from eris_monitor.alerts import load_alarm_policy
from eris_monitor.perception.models import apply_detector_thresholds, detector_thresholds


def test_active_detector_thresholds_are_applied(tmp_path):
    reg = {"active": {"detector": "m2"}, "models": [
        {"name": "m1", "alarm_thresholds": {"fire": 0.9}},
        {"name": "m2", "alarm_thresholds": {"fire": 0.6, "smoke": 0.55, "source": "eval/calibration_m2.json"}}]}
    (tmp_path / "registry.json").write_text(json.dumps(reg))
    thr = detector_thresholds(tmp_path)
    assert thr == {"fire": 0.6, "smoke": 0.55}
    pol = apply_detector_thresholds(load_alarm_policy(), thr)
    hz = pol["confirmation"]["hazards"]
    assert hz["fire"]["on_thr"] == 0.6 and hz["fire"]["off_thr"] < 0.6
    assert hz["smoke"]["on_thr"] == 0.55 and hz["leak"]["on_thr"] == 0.50   # other hazards untouched


def test_no_thresholds_leaves_the_policy_alone(tmp_path):
    (tmp_path / "registry.json").write_text(json.dumps({"active": {"detector": "m1"}, "models": [{"name": "m1"}]}))
    before = load_alarm_policy()
    assert apply_detector_thresholds(load_alarm_policy(), detector_thresholds(tmp_path)) == before
