"""Camera health: a camera that is lost, frozen or blacked out is noticed, and so is its recovery."""
import numpy as np
import pytest

from eris_monitor.perception.health import CameraHealth, HealthConfig

T0 = 1000.0


def live_frame(rng, level: float = 90.0) -> np.ndarray:
    """A picture with sensor noise, as a real camera gives even of a still room."""
    return np.clip(rng.normal(level, 12, (90, 160, 3)), 0, 255).astype(np.uint8)


def feed(health: CameraHealth, frames, t: float, dt: float = 0.2):
    """Push frames one tick apart; returns (changes, time after the last frame)."""
    changes = []
    for frame in frames:
        t += dt
        changes += health.on_frame(frame, t)
        changes += health.on_tick(t)
    return changes, t


@pytest.fixture()
def health():
    return CameraHealth("cam-1", HealthConfig())


def test_a_normal_picture_raises_nothing(health):
    rng = np.random.default_rng(0)
    assert health.state == "starting"
    changes, _ = feed(health, (live_frame(rng) for _ in range(100)), T0)
    assert changes == [] and health.state == "ok"


def test_no_frames_for_five_seconds_is_a_lost_camera_and_one_frame_ends_it(health):
    rng = np.random.default_rng(0)
    _, t = feed(health, (live_frame(rng) for _ in range(10)), T0)
    assert health.on_tick(t + 4.9) == []
    (opened,) = health.on_tick(t + 5.0)
    assert opened["change"] == "open" and opened["hazard"] == "camera_loss"
    assert opened["start_ts"] == pytest.approx(t)            # the loss started with the last frame seen
    assert health.state == "lost"
    assert health.on_tick(t + 9.0) == []                     # reported once, not every second
    health.open["camera_loss"]["event_id"] = "evt_1"
    (closed,) = health.on_frame(live_frame(rng), t + 12.0)
    assert closed == {"change": "close", "hazard": "camera_loss", "start_ts": pytest.approx(t), "ts": t + 12.0, "event_id": "evt_1"}
    assert health.state == "ok"


def test_a_camera_that_never_sends_a_frame_is_lost_too(health):
    assert health.on_tick(T0) == []
    assert health.on_tick(T0 + 4.0) == []
    (opened,) = health.on_tick(T0 + 5.5)
    assert opened["hazard"] == "camera_loss" and opened["start_ts"] == T0


def test_a_repeated_frame_is_frozen_after_eight_seconds_and_recovers_after_one(health):
    rng = np.random.default_rng(0)
    _, t = feed(health, (live_frame(rng) for _ in range(5)), T0)
    stuck = live_frame(rng)
    changes, t_frozen = feed(health, (stuck for _ in range(39)), t)          # 7.6 s of the same picture
    assert changes == []
    (opened,) = feed(health, [stuck, stuck, stuck], t_frozen)[0]
    assert opened["hazard"] == "camera_frozen" and health.state == "frozen"
    changes, _ = feed(health, (live_frame(rng) for _ in range(4)), t_frozen + 0.6)
    assert changes == []                                                      # not yet a full second of live picture
    changes, _ = feed(health, (live_frame(rng) for _ in range(3)), t_frozen + 1.4)
    assert [c["change"] for c in changes] == ["close"] and health.state == "ok"


def test_a_black_picture_is_dark_not_frozen(health):
    rng = np.random.default_rng(0)
    _, t = feed(health, (live_frame(rng) for _ in range(5)), T0)
    black = np.full((90, 160, 3), 3, np.uint8)
    changes, t = feed(health, (black for _ in range(60)), t)                  # 12 s: longer than both limits
    assert [(c["change"], c["hazard"]) for c in changes] == [("open", "camera_dark")]
    assert health.state == "dark"
    changes, _ = feed(health, (live_frame(rng) for _ in range(8)), t)
    assert [(c["change"], c["hazard"]) for c in changes] == [("close", "camera_dark")]


def test_a_dim_but_textured_picture_is_not_dark(health):
    rng = np.random.default_rng(0)
    changes, _ = feed(health, (live_frame(rng, level=30) for _ in range(60)), T0)
    assert changes == [] and health.state == "ok"


def test_losing_a_frozen_camera_replaces_the_lesser_fault(health):
    rng = np.random.default_rng(0)
    stuck = live_frame(rng)
    _, t = feed(health, (stuck for _ in range(50)), T0)
    assert health.state == "frozen"
    changes = health.on_tick(t + 5.0)
    assert [(c["change"], c["hazard"]) for c in changes] == [("close", "camera_frozen"), ("open", "camera_loss")]
    assert health.state == "lost"


def test_a_repeat_inside_the_cooldown_points_at_the_first_event(health):
    assert health.cooldown("camera_loss", T0, "evt_a") is None
    assert health.cooldown("camera_loss", T0 + 30, "evt_b") == "evt_a"
    assert health.cooldown("camera_dark", T0 + 30, "evt_c") is None             # per fault type
    assert health.cooldown("camera_loss", T0 + 61, "evt_d") is None
