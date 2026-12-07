"""Outbox writer and forwarder. See the package docstring for the behaviour."""
from __future__ import annotations

import logging
import random
import threading
from typing import Any, Callable

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import SQLAlchemyError

from ..db import Database, StorageError
from ..db.models import Outbox
from ..db.retry import RetryQueue
from ..schemas import T_ALERT_NEW, T_ALERT_UPDATED, T_APPROVAL, T_DECISION
from ..util import r3

log = logging.getLogger("eris_monitor.sync")

SYNC_TOPICS = (T_ALERT_NEW, T_ALERT_UPDATED, T_DECISION, T_APPROVAL)
ALARM_TOPICS = (T_ALERT_NEW, T_ALERT_UPDATED)   # never dropped while unsent
SYNCED_ALERT_CHANGES = ("acknowledged", "resolved")

# (url, json body) -> HTTP status code. Raises on a network error. Tests pass a fake.
Transport = Callable[[str, dict[str, Any]], int]


def http_transport(timeout_s: float = 10.0) -> Transport:
    def send(url: str, body: dict[str, Any]) -> int:
        import httpx    # imported here: with no shore URL configured this module never touches the network
        return httpx.post(url, json=body, timeout=timeout_s).status_code
    return send


def outbox_id(topic: str, msg: dict[str, Any]) -> str | None:
    """The idempotency key of a bus message, or None if it is not synced.

    Alert updates are synced only for status changes (acknowledged, resolved); evidence and explanation updates
    are not records of their own."""
    rid = msg.get("id")
    if not rid:
        return None
    if topic == T_ALERT_UPDATED:
        status = (msg.get("change") or {}).get("status")
        return f"{rid}:{status}" if status in SYNCED_ALERT_CHANGES else None
    return str(rid)


class SyncService:
    def __init__(self, bus, db: Database, clock, shore_url: str = "", transport: Transport | None = None,
                 batch: int = 50, max_rows: int = 50_000, max_age_s: float = 30 * 86400.0, vessel: str = "",
                 timeout_s: float = 10.0, base_backoff_s: float = 2.0, max_backoff_s: float = 300.0,
                 rng: random.Random | None = None) -> None:
        self.bus, self.db, self.clock = bus, db, clock
        self.shore_url = shore_url.strip()
        self.transport = transport or http_transport(timeout_s)
        self.batch, self.max_rows, self.max_age_s, self.vessel = max(1, batch), max_rows, max_age_s, vessel
        self.base_backoff_s, self.max_backoff_s = base_backoff_s, max_backoff_s
        self.rng = rng or random.Random()
        self.retry = RetryQueue("sync.outbox")      # outbox writes that hit a storage failure wait here
        self._lock = threading.Lock()
        self._last_ts = 0.0
        self._inserts = 0
        self._failures = 0          # consecutive failed sends; drives the backoff
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_success_ts: float | None = None
        self.last_error: str | None = None
        self.dropped = 0

    @property
    def enabled(self) -> bool:
        return bool(self.shore_url)

    # ---- queueing ----------------------------------------------------------------------------
    def start(self) -> "SyncService":
        for t in SYNC_TOPICS:
            self.bus.subscribe(t, self._on_message, f"sync.{t}")
        if self.enabled:
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="sync-forwarder", daemon=True)
            self._thread.start()
            log.info("shore sync on: forwarding to %s", self.shore_url)
        else:
            log.info("shore sync off (no shore URL): records are queued in the outbox only")
        return self

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def _on_message(self, topic: str, msg: dict[str, Any]) -> None:
        self.enqueue(topic, msg)

    def _stamp(self) -> float:
        # created_ts must be strictly increasing so that order is total even when the clock does not move
        with self._lock:
            ts = max(self.clock.now(), self._last_ts + 1e-6)
            self._last_ts = ts
            return ts

    def enqueue(self, topic: str, msg: dict[str, Any]) -> bool:
        """Queue one bus message. Returns False if it is not synced or storage failed (then retried later)."""
        oid = outbox_id(topic, msg)
        if oid is None:
            return False
        ts = self._stamp()
        payload = dict(msg)

        def write() -> None:
            with self.db.write() as s:
                if s.get(Outbox, oid) is None:      # the same record seen twice is queued once
                    s.add(Outbox(id=oid, topic=topic, payload=payload, created_ts=ts, attempts=0, next_try_ts=ts))

        ok = self.retry.run(f"outbox {oid}", write)
        self._inserts += 1
        if self._inserts % 500 == 0:
            self.prune()
        self._wake.set()
        return ok

    # ---- forwarding --------------------------------------------------------------------------
    def _backoff(self) -> float:
        delay = min(self.max_backoff_s, self.base_backoff_s * 2 ** max(0, self._failures - 1))
        return delay * (0.5 + 0.5 * self.rng.random())     # "equal jitter": between half and the full delay

    def pump(self, now: float | None = None) -> int:
        """Try to send the oldest batch once. Returns how many records the shore accepted."""
        if not self.enabled:
            return 0
        now = self.clock.now() if now is None else now
        with self.db.read() as s:
            rows = list(s.scalars(select(Outbox).where(Outbox.sent_ts.is_(None))
                                  .order_by(Outbox.created_ts, Outbox.id).limit(self.batch)))
        if not rows or rows[0].next_try_ts > now:   # nothing queued, or still backing off
            return 0
        ids = [r.id for r in rows]
        body = {"vessel": self.vessel, "sent_ts": r3(now),
                "records": [{"id": r.id, "topic": r.topic, "created_ts": r.created_ts, "attempt": r.attempts + 1,
                             "payload": r.payload} for r in rows]}
        try:
            status = int(self.transport(self.shore_url, body))
            error = None if 200 <= status < 300 else f"shore answered HTTP {status}"
        except Exception as exc:    # network errors of any kind: keep the rows, back off
            error = f"{type(exc).__name__}: {exc}"[:300]
        delay = 0.0
        if error is not None:
            self._failures += 1
            delay = self._backoff()
        try:
            with self.db.write() as s:
                if error is None:
                    s.execute(update(Outbox).where(Outbox.id.in_(ids)).values(
                        sent_ts=now, attempts=Outbox.attempts + 1))
                else:
                    s.execute(update(Outbox).where(Outbox.id.in_(ids)).values(
                        attempts=Outbox.attempts + 1, next_try_ts=now + delay))
        except StorageError as exc:
            # Sent but not marked: the batch goes again later with the same ids (at-least-once).
            self.last_error = f"outbox not updated: {exc}"
            return 0
        if error is None:
            self._failures = 0
            self.last_success_ts = now
            return len(ids)
        self.last_error = error
        log.warning("shore sync: %d record(s) not delivered (%s); retry in %.1f s", len(ids), error, delay)
        return 0

    def _next_try(self) -> float | None:
        with self.db.read() as s:
            return s.scalar(select(Outbox.next_try_ts).where(Outbox.sent_ts.is_(None))
                            .order_by(Outbox.created_ts, Outbox.id).limit(1))

    def _run(self) -> None:
        last_prune = 0.0
        while not self._stop.is_set():
            self.retry.flush()
            try:
                sent = self.pump()
            except Exception:
                log.exception("shore sync: pump failed")
                sent = 0
            now = self.clock.now()
            if now - last_prune > 600:
                last_prune = now
                try:
                    self.prune(now)
                except StorageError as exc:
                    self.last_error = f"prune failed: {exc}"
            if sent >= self.batch:
                continue            # more may be waiting
            try:
                nxt = self._next_try()
            except SQLAlchemyError:
                nxt = None
            wait = 5.0 if nxt is None else min(5.0, max(0.2, nxt - now))
            self._wake.wait(wait)
            self._wake.clear()

    # ---- bounding the table --------------------------------------------------------------------
    def _delete_oldest(self, s, where, n: int) -> int:
        ids = list(s.scalars(select(Outbox.id).where(*where).order_by(Outbox.created_ts).limit(n)))
        for i in range(0, len(ids), 500):
            s.execute(delete(Outbox).where(Outbox.id.in_(ids[i:i + 500])))
        return len(ids)

    def prune(self, now: float | None = None) -> int:
        """Apply the age and row caps. Returns how many rows were deleted."""
        now = self.clock.now() if now is None else now
        gone = 0
        with self.db.write() as s:
            res = s.execute(delete(Outbox).where(Outbox.sent_ts.is_not(None), Outbox.sent_ts < now - self.max_age_s))
            gone += res.rowcount or 0
            excess = (s.scalar(select(func.count()).select_from(Outbox)) or 0) - self.max_rows
            if excess > 0:
                excess -= (n := self._delete_oldest(s, [Outbox.sent_ts.is_not(None)], excess))
                gone += n
            if excess > 0:
                # Still over the cap with only unsent rows: drop the oldest unsent governor records, never alarms.
                n = self._delete_oldest(s, [Outbox.sent_ts.is_(None), Outbox.topic.not_in(ALARM_TOPICS)], excess)
                gone += n
                self.dropped += n
                if n:
                    log.warning("shore sync: outbox over %d rows; dropped %d unsent governor record(s)",
                                self.max_rows, n)
        return gone

    # ---- status ----------------------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        with self.db.read() as s:
            queued = s.scalar(select(func.count()).select_from(Outbox).where(Outbox.sent_ts.is_(None))) or 0
            sent = s.scalar(select(func.count()).select_from(Outbox).where(Outbox.sent_ts.is_not(None))) or 0
            nxt = s.scalar(select(Outbox.next_try_ts).where(Outbox.sent_ts.is_(None))
                           .order_by(Outbox.created_ts, Outbox.id).limit(1))
        return {"enabled": self.enabled, "shore_url": self.shore_url or None, "queued": queued, "sent": sent,
                "last_success_ts": self.last_success_ts, "last_error": self.last_error,
                "next_try_ts": nxt if self.enabled else None, "consecutive_failures": self._failures,
                "dropped_unsent": self.dropped, "pending_writes": self.retry.pending, "max_rows": self.max_rows}
