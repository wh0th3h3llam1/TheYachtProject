"""The detectors on the synthetic scenes: each hazard is found, the hard negatives stay quiet.

The scenes are drawings with a known start frame for every hazard, so these tests pin down
behaviour (what fires, how soon, for how long). They say nothing about accuracy on real
footage; that is measured separately on the video benchmark.
"""
import dataclasses
import functools
import json

import numpy as np
import pytest

from eris_monitor.perception.analyzer import SIM_PERSON_DETECTOR, AnalyzerConfig, FrameAnalyzer, compose
from eris_monitor.perception.rules import Persistence
from eris_monitor.sim.scenes import FPS, H, W, Scene, make_effect

STEP = 3            # analyse every third frame: 5 frames a second, the default processing rate
ONSET = 2.0         # every hazard below starts at frame 30
ATTENDED = AnalyzerConfig()
UNATTENDED = dataclasses.replace(ATTENDED, attended=False)
HAZARDS = ("smoke", "fire", "leak", "overheating", "abnormal_motion")


@functools.lru_cache(maxsize=None)
def run(kind: str, effects: tuple, seconds: float, scene_kw: tuple = ()):
    """Render a scene and measure it at 5 frames a second. Cached: several tests share a run."""
    scene = Scene(kind=kind, seed=7, **dict(scene_kw))
    for name, kw in effects:
        scene.add(make_effect(name, rng=np.random.default_rng(3), **dict(kw)))
    analyzer = FrameAnalyzer(kind, config=AnalyzerConfig())
    out = []
    for i in range(int(seconds * FPS)):
        frame = scene.frame()
        if i % STEP:
            continue
        people = [[x / W, y / H, bw / W, bh / H] for x, y, bw, bh in scene.last_people]
        out.append(analyzer.measure(frame, i / FPS, people))
    return out


def effect(name: str, **kw):
    return (name, tuple(sorted({"start": 30, **kw}.items())))


def series(measurements, cls: str, cfg: AnalyzerConfig = ATTENDED) -> list[tuple[float, float]]:
    """(time, best confidence of ``cls``) for every analysed frame."""
    out = []
    for m in measurements:
        found = [c["confidence"] for c in compose(m, cfg)[0] if c["cls"] == cls]
        out.append((m["t"], max(found, default=0.0)))
    return out


def first_at(points, threshold: float) -> float | None:
    return next((t for t, v in points if v >= threshold), None)


def peak(points, t0: float = 0.0, t1: float = 1e9) -> float:
    return max((v for t, v in points if t0 <= t <= t1), default=0.0)


def low(points, t0: float, t1: float = 1e9) -> float:
    return min((v for t, v in points if t0 <= t <= t1), default=0.0)


# ------------------------------------------------------------------------------ negatives
def test_a_quiet_room_reports_nothing():
    m = run("rgb", (), 12)
    assert all(compose(x, UNATTENDED)[0] == [] for x in m)


@pytest.mark.parametrize("effects, scene_kw", [((("lighting", ()),), ()), ((), (("orange_part", True),))],
                         ids=["lights switched", "orange machine part"])
def test_hard_negatives_stay_quiet(effects, scene_kw):
    m = run("rgb", effects, 12, scene_kw)
    for hazard in HAZARDS:
        assert peak(series(m, hazard, UNATTENDED)) < 0.3, hazard


def test_a_thermal_camera_at_rest_reports_nothing():
    assert all(compose(x, ATTENDED)[0] == [] for x in run("thermal", (), 10))


# ------------------------------------------------------------------------------ hazards
def test_smoke_is_found_within_a_second_and_stays_reported_while_it_lasts():
    smoke = series(run("rgb", (effect("smoke"),), 20), "smoke")
    assert peak(smoke, 0, ONSET - 0.01) == 0.0
    assert first_at(smoke, 0.45) <= ONSET + 1.0
    # Eighteen seconds in, the plume has long been part of the picture. It must still be reported.
    assert low(smoke, ONSET + 2.0) >= 0.8


def test_smoke_clears_once_the_plume_has_gone():
    smoke = series(run("rgb", (effect("smoke", stop_at=120),), 26), "smoke")  # source stops at 8 s
    assert low(smoke, 3.0, 8.0) >= 0.8
    assert peak(smoke, 23.0) < 0.2


def test_fire_is_found_and_its_glow_is_neither_smoke_nor_motion():
    m = run("rgb", (effect("fire"),), 14)
    fire = series(m, "fire")
    assert first_at(fire, 0.45) <= ONSET + 1.2
    assert low(fire, ONSET + 2.0) >= 0.5               # it flickers, but never near the 0.20 closing threshold
    assert peak(series(m, "smoke")) < 0.3
    assert peak(series(m, "abnormal_motion", UNATTENDED)) < 0.3


def test_a_leak_is_found_as_it_spreads_and_stays_reported():
    m = run("rgb", (effect("leak"),), 40)
    leak = series(m, "leak")
    assert first_at(leak, 0.5) <= ONSET + 5.0          # the puddle takes ten seconds to spread
    assert low(leak, ONSET + 7.0) >= 0.9               # half a minute later it has not faded from view
    assert peak(series(m, "abnormal_motion", UNATTENDED)) < 0.3


def test_a_thermal_hot_spot_is_found():
    hot = series(run("thermal", (effect("overheating"),), 16), "overheating")
    assert first_at(hot, 0.5) <= ONSET + 6.0           # the spot takes nine seconds to reach full heat
    assert low(hot, ONSET + 8.0) >= 0.9


def test_a_rolling_drum_is_abnormal_motion_whether_or_not_people_are_expected():
    m = run("rgb", (effect("loose_object"),), 10)
    for cfg in (ATTENDED, UNATTENDED):
        motion = series(m, "abnormal_motion", cfg)
        assert peak(motion, 0, ONSET) == 0.0
        assert first_at(motion, 0.5) <= ONSET + 2.0
        assert low(motion, ONSET + 2.5) >= 0.8


# ------------------------------------------------------------------------------ people
def test_a_person_walking_through_an_attended_space_is_noted_but_is_not_abnormal_motion():
    m = run("rgb", (effect("person"),), 13)
    people = [c for x in m for c in compose(x, ATTENDED)[0] if c["cls"] == "person"]
    assert people and all(c["detector"] == SIM_PERSON_DETECTOR for c in people)
    assert peak(series(m, "abnormal_motion", ATTENDED)) < 0.3


def test_the_same_person_in_an_unattended_space_is_abnormal_motion():
    m = run("rgb", (effect("person"),), 13)
    motion = series(m, "abnormal_motion", UNATTENDED)
    assert first_at(motion, 0.5) <= ONSET + 2.5
    notes = {c["note"] for x in m for c in compose(x, UNATTENDED)[0] if c["cls"] == "abnormal_motion"}
    assert notes == {"person in view"}


def test_hot_work_shows_a_flame_and_the_person_holding_it():
    m = run("rgb", (effect("hot_work"),), 10)
    both = 0
    for x in m:
        found = {c["cls"]: c for c in compose(x, ATTENDED)[0]}
        both += "person" in found and found.get("fire", {}).get("confidence", 0) >= 0.45
    assert both >= 25                                   # practically every frame once the torch is lit
    assert peak(series(m, "abnormal_motion", ATTENDED)) < 0.3


# ------------------------------------------------------------------------------ plumbing
def test_a_measurement_survives_json_and_replays_to_the_same_detections():
    for x in run("rgb", (effect("smoke"),), 20)[::7]:
        assert compose(json.loads(json.dumps(x)), ATTENDED) == compose(x, ATTENDED)


def test_rules_can_be_switched_off_for_ablations():
    cfg = dataclasses.replace(ATTENDED, use_rules=False)
    assert all(compose(x, cfg)[0] == [] for x in run("rgb", (effect("smoke"),), 20))


def test_movement_must_last_before_it_counts():
    p = Persistence()
    assert [round(p.update(1.0, 0.2), 2) for _ in range(3)] == [0.0, 0.0, 0.17]   # 0.2, 0.4, 0.6 s
    for _ in range(6):
        p.update(1.0, 0.2)
    assert p.update(1.0, 0.2) == 1.0
    p.update(0.0, 0.2)                                   # a short gap winds the clock back, it does not reset it
    assert p.update(1.0, 0.2) == 1.0
    for _ in range(8):
        p.update(0.0, 0.2)
    assert p.update(1.0, 0.2) == 0.0
