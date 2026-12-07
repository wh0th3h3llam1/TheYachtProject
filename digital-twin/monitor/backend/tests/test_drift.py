"""Drift monitoring: PSI and KS separate a shifted distribution from an unshifted one."""
import numpy as np

from eris_monitor.bus import InProcBus
from eris_monitor.mlops import DRIFT, WATCH, DriftMonitor, ks_statistic, psi


def test_psi_and_ks_are_small_for_the_same_distribution_and_large_for_a_shift():
    rng = np.random.default_rng(0)
    ref = rng.normal(0.0, 1.0, 5000)
    same = rng.normal(0.0, 1.0, 5000)
    shifted = rng.normal(1.0, 1.0, 5000)
    assert psi(ref, same) < WATCH
    assert ks_statistic(ref, same) < 0.05
    assert psi(ref, shifted) > DRIFT
    assert ks_statistic(ref, shifted) > 0.3
    assert WATCH <= psi(ref, rng.normal(0.4, 1.0, 5000)) < DRIFT    # a moderate shift lands in "watch"


def test_psi_handles_many_identical_reference_values():
    ref = np.r_[np.zeros(900), np.linspace(0, 1, 100)]
    assert np.isfinite(psi(ref, ref))
    assert psi(ref, ref) < 1e-9
    assert psi(ref, np.ones(500)) > DRIFT


def _frame(camera, confs):
    return {"camera": camera, "space": "engine_room", "statements": [{"confidence": float(c)} for c in confs]}


def test_monitor_from_bus_messages_flags_only_the_shifted_camera_and_sensor():
    rng = np.random.default_rng(1)
    bus = InProcBus(threaded=False)
    mon = DriftMonitor(bus, ref_size=1000, window=1000, min_current=200).start()

    def feed(n, cam1_mean, resid_mean):
        for _ in range(n):
            bus.publish("perception/cam-1/detections", _frame("cam-1", np.clip(rng.normal(cam1_mean, 0.05, 1), 0, 1)))
            bus.publish("perception/cam-2/detections", _frame("cam-2", np.clip(rng.normal(0.7, 0.05, 1), 0, 1)))
            bus.publish("telemetry/oil-temp", {"sensor_id": "oil-temp", "value": 80 + rng.normal(resid_mean, 0.5),
                                               "baseline": 80.0})
            bus.publish("telemetry/sea-temp", {"sensor_id": "sea-temp", "value": 20 + rng.normal(0, 0.3),
                                               "baseline": 20.0})
            bus.publish("telemetry/sea-temp", {"sensor_id": "sea-temp", "value": 21.0, "baseline": None})  # skipped

    feed(1000, 0.7, 0.0)                         # reference window, captured at start-up
    assert mon.report()["status"] == "collecting"
    feed(1000, 0.7, 0.0)                         # same conditions
    rep = {c["key"]: c for c in mon.report()["channels"]}
    assert set(rep) == {"camera:cam-1", "camera:cam-2", "residual:oil-temp", "residual:sea-temp"}
    assert all(c["status"] == "ok" for c in rep.values()), rep
    assert rep["residual:sea-temp"]["n_reference"] == 1000    # the samples without a baseline were not counted

    feed(1000, 0.55, 2.0)                        # cam-1 scores drop (dirty lens); oil temp runs 2 degC above model
    rep = {c["key"]: c for c in mon.report()["channels"]}
    assert rep["camera:cam-1"]["status"] == "drift" and rep["camera:cam-1"]["ks"] > 0.5
    assert rep["residual:oil-temp"]["status"] == "drift"
    assert rep["camera:cam-2"]["status"] == "ok" and rep["residual:sea-temp"]["status"] == "ok"
    summary = mon.summary()
    assert summary["status"] == "drift" and set(summary["drift"]) == {"camera:cam-1", "residual:oil-temp"}

    mon.recapture("camera:cam-1")               # recommissioned: the next values become the reference
    assert mon.channel("camera:cam-1")["status"] == "collecting"


def test_the_rolling_window_recovers_when_the_shift_goes_away():
    rng = np.random.default_rng(2)
    mon = DriftMonitor(ref_size=300, window=300, min_current=100)
    for x in rng.normal(0, 1, 300):
        mon.observe("residual:x", x)
    for x in rng.normal(2, 1, 300):
        mon.observe("residual:x", x)
    assert mon.channel("residual:x")["status"] == "drift"
    for x in rng.normal(0, 1, 300):             # the shifted values roll out of the window
        mon.observe("residual:x", x)
    assert mon.channel("residual:x")["status"] == "ok"
