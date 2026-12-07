"""Store-and-forward sync: queue while offline, deliver when the shore answers, stable ids, order, bounded table."""
import random
import time

import pytest
from sqlalchemy import select

from eris_monitor.bus import InProcBus
from eris_monitor.clock import SimClock
from eris_monitor.db import Database
from eris_monitor.db.models import Outbox
from eris_monitor.schemas import T_ALERT_NEW, T_ALERT_UPDATED, T_APPROVAL, T_DECISION
from eris_monitor.sync import SyncService, outbox_id

URL = "http://shore.test/ingest"


class FakeShore:
    """Records every POST. ``mode``: "up" (200), "down" (connection refused), or an HTTP status to answer."""

    def __init__(self) -> None:
        self.mode: object = "up"
        self.posts: list[dict] = []
        self.stored: dict[str, dict] = {}    # what a de-duplicating shore keeps, by id

    def __call__(self, url: str, body: dict) -> int:
        if self.mode == "down":
            raise ConnectionError("connection refused")
        self.posts.append(body)
        if self.mode == "up":
            for r in body["records"]:
                self.stored.setdefault(r["id"], r)
            return 200
        for r in body["records"]:        # the shore stored them but its answer says otherwise (lost 2xx)
            self.stored.setdefault(r["id"], r)
        return int(self.mode)

    @property
    def sent_ids(self) -> list[str]:
        return [r["id"] for b in self.posts for r in b["records"]]


@pytest.fixture()
def env():
    db = Database("sqlite://")
    db.create_all()
    bus = InProcBus(threaded=False)
    clock = SimClock()
    yield db, bus, clock
    db.dispose()


def make(env, url=URL, shore=None, **kw):
    db, bus, clock = env
    svc = SyncService(bus, db, clock, url, transport=shore or FakeShore(), rng=random.Random(1), **kw)
    for t in (T_ALERT_NEW, T_ALERT_UPDATED, T_DECISION, T_APPROVAL):   # subscribe without starting the thread
        bus.subscribe(t, svc._on_message, "sync")
    return svc


def alert(i: int) -> dict:
    return {"id": f"alt-{i}", "type": "alert", "hazard": "smoke", "status": "active"}


def decision(i: int) -> dict:
    return {"id": f"dec-{i}", "type": "decision", "outcome": "allow"}


def test_records_queue_while_no_shore_is_configured(env):
    db, bus, clock = env
    shore = FakeShore()
    svc = make(env, url="", shore=shore)
    svc.start()                                       # no shore URL: subscribes, starts no thread
    assert svc._thread is None
    bus.publish(T_ALERT_NEW, alert(1))
    bus.publish(T_DECISION, decision(1))
    bus.publish(T_APPROVAL, {"id": "apr-1", "type": "approval", "kind": "approve"})
    assert svc.pump() == 0
    st = svc.status()
    assert st["enabled"] is False and st["queued"] == 3 and st["sent"] == 0
    assert shore.posts == []                          # nothing was sent anywhere


def test_only_alert_status_changes_are_synced_with_stable_ids(env):
    db, bus, _ = env
    make(env)
    bus.publish(T_ALERT_NEW, alert(1))
    bus.publish(T_ALERT_NEW, alert(1))                                        # seen twice, queued once
    bus.publish(T_ALERT_UPDATED, {**alert(1), "change": {"evidence": ["clip.mp4"]}})   # not a record of its own
    bus.publish(T_ALERT_UPDATED, {**alert(1), "status": "acknowledged", "change": {"status": "acknowledged"}})
    bus.publish(T_ALERT_UPDATED, {**alert(1), "status": "resolved", "change": {"status": "resolved"}})
    with db.read() as s:
        ids = list(s.scalars(select(Outbox.id).order_by(Outbox.created_ts)))
    assert ids == ["alt-1", "alt-1:acknowledged", "alt-1:resolved"]
    assert outbox_id(T_DECISION, decision(7)) == "dec-7"


def test_delivery_resumes_after_the_shore_comes_back(env):
    db, bus, clock = env
    shore = FakeShore()
    svc = make(env, shore=shore)
    for i in range(3):
        bus.publish(T_ALERT_NEW, alert(i))
    shore.mode = "down"
    assert svc.pump() == 0
    st = svc.status()
    assert st["queued"] == 3 and "ConnectionError" in st["last_error"]
    assert st["next_try_ts"] > clock.now()            # backing off
    shore.mode = "up"
    assert svc.pump() == 0 and shore.posts == []      # still inside the backoff: no attempt
    clock.advance(10)
    assert svc.pump() == 3
    st = svc.status()
    assert st["queued"] == 0 and st["sent"] == 3 and st["last_success_ts"] == clock.now()
    with db.read() as s:
        assert {r.attempts for r in s.scalars(select(Outbox))} == {2}


def test_backoff_grows_exponentially_with_jitter(env):
    svc = make(env, base_backoff_s=2.0, max_backoff_s=60.0)
    delays = []
    for n in range(1, 8):
        svc._failures = n
        delays.append(svc._backoff())
    for n, d in enumerate(delays, start=1):
        full = min(60.0, 2.0 * 2 ** (n - 1))
        assert full / 2 <= d <= full


def test_a_lost_acknowledgement_resends_the_same_ids_and_the_shore_keeps_one_copy(env):
    db, bus, clock = env
    shore = FakeShore()
    svc = make(env, shore=shore)
    for i in range(4):
        bus.publish(T_DECISION, decision(i))
    shore.mode = 503                                  # stored on shore, but the answer is an error
    assert svc.pump() == 0
    clock.advance(10)
    shore.mode = "up"
    assert svc.pump() == 4
    first, second = shore.posts
    assert [r["id"] for r in first["records"]] == [r["id"] for r in second["records"]]   # same ids on retry
    assert [r["attempt"] for r in second["records"]] == [2, 2, 2, 2]
    assert sorted(shore.stored) == [f"dec-{i}" for i in range(4)]                        # no duplicates kept
    clock.advance(10)
    assert svc.pump() == 0 and len(shore.posts) == 2  # sent rows are not sent again


def test_order_is_preserved_across_batches_and_failures(env):
    db, bus, clock = env
    shore = FakeShore()
    svc = make(env, shore=shore, batch=50)
    expected = []
    for i in range(120):
        if i % 3 == 0:
            bus.publish(T_ALERT_NEW, alert(i))
            expected.append(f"alt-{i}")
        else:
            bus.publish(T_DECISION, decision(i))
            expected.append(f"dec-{i}")
    assert svc.pump() == 50
    shore.mode = "down"
    assert svc.pump() == 0
    clock.advance(1000)
    shore.mode = "up"
    assert svc.pump() == 50
    bus.publish(T_DECISION, decision(999))            # arrives late: goes after everything already queued
    expected.append("dec-999")
    clock.advance(1)
    while svc.pump():
        pass
    assert shore.sent_ids == expected


def test_the_cap_drops_sent_rows_first_and_never_unsent_alarms(env):
    db, bus, clock = env
    shore = FakeShore()
    svc = make(env, shore=shore, max_rows=10)
    for i in range(6):
        bus.publish(T_DECISION, decision(i))
    assert svc.pump() == 6                            # 6 sent rows
    for i in range(8):
        bus.publish(T_ALERT_NEW, alert(i))
    for i in range(6, 10):
        bus.publish(T_DECISION, decision(i))          # 12 unsent rows: 8 alarms, 4 decisions
    svc.prune()
    with db.read() as s:
        left = {r.id: r.sent_ts for r in s.scalars(select(Outbox))}
    assert len(left) == 10
    assert all(ts is None for ts in left.values())    # every sent row went first
    assert {f"alt-{i}" for i in range(8)} <= set(left)
    assert set(left) - {f"alt-{i}" for i in range(8)} == {"dec-8", "dec-9"}   # the two oldest decisions went
    assert svc.status()["dropped_unsent"] == 2

    for i in range(8, 20):
        bus.publish(T_ALERT_NEW, alert(i))            # only alarms over the cap: nothing more is dropped
    svc.prune()
    with db.read() as s:
        ids = set(s.scalars(select(Outbox.id)))
    assert {f"alt-{i}" for i in range(20)} <= ids


def test_sent_rows_older_than_the_age_limit_are_deleted(env):
    db, bus, clock = env
    svc = make(env, max_age_s=3600)
    bus.publish(T_DECISION, decision(1))
    assert svc.pump() == 1
    bus.publish(T_ALERT_NEW, alert(1))                # unsent: kept whatever its age
    clock.advance(7200)
    assert svc.prune() == 1
    assert svc.status()["queued"] == 1 and svc.status()["sent"] == 0


def test_storage_failure_while_queueing_is_retried(env):
    db, bus, clock = env
    svc = make(env)
    db.fail_writes = True
    bus.publish(T_ALERT_NEW, alert(1))
    assert svc.retry.pending == 1
    db.fail_writes = False
    svc.retry.flush()
    assert svc.status()["queued"] == 1


def test_the_forwarder_thread_delivers(env):
    db, bus, clock = env
    shore = FakeShore()
    svc = SyncService(bus, db, clock, URL, transport=shore).start()
    try:
        bus.publish(T_ALERT_NEW, alert(1))
        deadline = time.time() + 5
        while not shore.posts and time.time() < deadline:
            time.sleep(0.02)
        assert shore.sent_ids == ["alt-1"]
    finally:
        svc.stop()


def test_api_reports_sync_and_drift_status(tmp_path):
    from fastapi.testclient import TestClient

    from eris_monitor.api import create_app
    from eris_monitor.config import Settings
    from eris_monitor.runtime import Runtime
    s = Settings(var_dir=tmp_path, database_url=f"sqlite:///{(tmp_path / 't.db').as_posix()}")
    assert s.shore_url == ""                          # default: queue only
    rt = Runtime(s, commission_s=60, with_cameras=False, with_models=False)
    rt.sync.enqueue(T_DECISION, decision(1))          # what the bus handler does once the runtime is started
    with TestClient(create_app(rt)) as c:
        st = c.get("/api/sync").json()
        assert st["enabled"] is False and st["queued"] == 1 and st["sent"] == 0
        assert st["last_success_ts"] is None and st["last_error"] is None
        drift = c.get("/api/drift").json()
        assert drift["status"] == "collecting" and drift["thresholds"] == {"watch": 0.1, "drift": 0.25}
        assert c.get("/api/health").json()["drift"]["status"] == "collecting"
    assert rt.sync._thread is None
    rt.db.dispose()
