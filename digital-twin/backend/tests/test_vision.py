import json
from pathlib import Path

import pytest

from eris.vision import CLASSES, cameras
from eris.vision.confirm import Box, Confirmer
from eris.vision.detector import class_map

FIRE = Box("fire", 0.8, (0.1, 0.1, 0.2, 0.2))


def test_confirms_on_third_of_five_frames():
    c = Confirmer(k=3, n=5)
    hits = [c.feed("cam1", t, [FIRE] if t in (0, 2, 3) else [], CLASSES) for t in range(5)]
    assert [len(h) for h in hits] == [0, 0, 0, 1, 0]
    assert hits[3][0].first_t == 0 and hits[3][0].cls == "fire"


def test_low_confidence_and_other_cameras_do_not_count():
    c = Confirmer(k=3, n=5, min_conf=0.5)
    weak = Box("fire", 0.3, (0, 0, 1, 1))
    assert not any(c.feed("cam1", t, [weak], CLASSES) for t in range(5))
    for t in range(2):
        c.feed("cam1", t, [FIRE], CLASSES)
    assert c.feed("cam2", 2, [FIRE], CLASSES) == []  # windows are per camera


def test_cooldown_keeps_one_alarm_per_fire():
    c = Confirmer(k=1, n=1, cooldown_s=60)
    assert len(c.feed("cam1", 0, [FIRE], CLASSES)) == 1
    assert c.feed("cam1", 30, [FIRE], CLASSES) == []
    assert len(c.feed("cam1", 61, [FIRE], CLASSES)) == 1


def test_bad_rule_is_refused():
    with pytest.raises(ValueError):
        Confirmer(k=6, n=5)


def test_class_map_uses_only_known_classes():
    assert class_map({0: "person", 1: "Fire", 2: "smoke", 3: "spark", 4: "alarm light"}) == {
        1: "fire", 2: "smoke", 3: "sparks", 4: "alarm_beacon"}
    assert class_map({0: "person", 1: "car"}) == {}


def test_camera_list_and_tracks_are_consistent():
    cams = cameras.load()
    assert [c.id for c in cams] == ["cam1", "cam2", "cam3", "cam4"]
    for c in cams:
        assert (cameras.MEDIA / c.src).exists(), c.src
        assert all(0 <= v <= 1 for v in c.crop)
        if c.public()["track_url"]:
            track = json.loads((cameras.MEDIA / "tracks" / c.track).read_text())
            assert track["camera"] == c.id
            assert all(d["cls"] in CLASSES and d["first_t"] <= d["t"] for d in track["confirmed"])


async def test_detection_opens_one_alarm_and_resolve_clears_it(store):
    from eris.live import Hub
    from eris.vision.service import VisionService
    hub = Hub(); q = hub.subscribe()
    svc = VisionService(store, hub)
    first = await svc.record(camera="cam1", cls="fire", conf=0.9, box=[0, 0, 0.5, 0.5], source="simulated", video_t=9.0)
    again = await svc.record(camera="cam1", cls="fire", conf=0.92, box=[0, 0, 0.5, 0.5], source="simulated")
    assert first["event"]["code"] == "vision.fire" and first["event"]["severity"] == "alarm"
    assert again["event"] is None  # same camera and class: still one open alarm
    assert len(await svc.recent()) == 2
    assert [m["type"] for m in [q.get_nowait() for _ in range(q.qsize())]] == ["vision", "event", "vision"]
    assert await svc.resolve() == 1
    assert not await store.events(open_only=True)
