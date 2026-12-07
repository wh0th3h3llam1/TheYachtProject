"""Event bus abstraction.

The services only know ``publish(topic, payload)`` and ``subscribe(pattern, handler)`` with
MQTT topic syntax (``+`` matches one level, ``#`` the rest). Two implementations:

* :class:`InProcBus` for the single-process deployment, the tests and the replay harness.
  In synchronous mode it delivers messages in publish order on the caller's thread, which
  makes a replay deterministic. In threaded mode a single dispatcher thread delivers them.
* ``MqttBus`` (see ``mqtt.py``) for the multi-container deployment, over Mosquitto.

Handlers must be quick. Slow work (model calls, video encoding) belongs on the worker's own
queue so that the alarm path is never waiting behind it.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from collections import deque
from typing import Any, Callable

log = logging.getLogger("eris_monitor.bus")
Handler = Callable[[str, dict[str, Any]], None]


def topic_matches(pattern: str, topic: str) -> bool:
    p, t = pattern.split("/"), topic.split("/")
    for i, part in enumerate(p):
        if part == "#":
            return True
        if i >= len(t):
            return False
        if part != "+" and part != t[i]:
            return False
    return len(p) == len(t)


class Bus:
    def publish(self, topic: str, payload: dict[str, Any]) -> None:
        raise NotImplementedError

    def unsubscribe(self, name: str) -> None:
        """Remove every handler subscribed under ``name`` (used by short-lived web clients)."""

    def subscribe(self, pattern: str, handler: Handler, name: str = "") -> None:
        raise NotImplementedError

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def drain(self, timeout: float = 5.0) -> None:
        """Block until everything published so far has been delivered."""

    @property
    def connected(self) -> bool:
        return True

    def stats(self) -> dict[str, Any]:
        return {}


class InProcBus(Bus):
    def __init__(self, threaded: bool = False) -> None:
        self.threaded = threaded
        self._subs: list[tuple[str, Handler, str]] = []
        self._lock = threading.RLock()
        self._pending: deque[tuple[str, dict]] = deque()
        self._draining = False
        self._q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.published = 0
        self.delivered = 0
        self.handler_errors = 0

    def subscribe(self, pattern: str, handler: Handler, name: str = "") -> None:
        with self._lock:
            self._subs.append((pattern, handler, name or getattr(handler, "__qualname__", "handler")))

    def unsubscribe(self, name: str) -> None:
        with self._lock:
            self._subs = [s for s in self._subs if s[2] != name]

    def _deliver(self, topic: str, payload: dict) -> None:
        with self._lock:
            subs = list(self._subs)
        for pattern, handler, name in subs:
            if topic_matches(pattern, topic):
                try:
                    handler(topic, payload)
                    self.delivered += 1
                except Exception:  # one bad subscriber must not stop the others
                    self.handler_errors += 1
                    log.exception("handler %s failed on %s", name, topic)

    def publish(self, topic: str, payload: dict[str, Any]) -> None:
        self.published += 1
        if self.threaded and self._thread is not None:
            self._q.put((topic, payload))
            return
        # Synchronous run-to-completion: a handler that publishes does not recurse; its
        # message is queued and delivered after the current one, so order is publish order.
        with self._lock:
            self._pending.append((topic, payload))
            if self._draining:
                return
            self._draining = True
        try:
            while True:
                with self._lock:
                    if not self._pending:
                        self._draining = False
                        return
                    t, p = self._pending.popleft()
                self._deliver(t, p)
        except BaseException:
            with self._lock:
                self._draining = False
            raise

    def start(self) -> None:
        if not self.threaded or self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="bus-dispatch", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                item = self._q.get(timeout=0.2)
            except queue.Empty:
                continue
            if item is None:
                self._q.task_done()
                break
            try:
                self._deliver(*item)
            finally:
                self._q.task_done()

    def stop(self) -> None:
        if self._thread is None:
            return
        self._stop.set()
        self._q.put(None)
        self._thread.join(timeout=3)
        self._thread = None

    def drain(self, timeout: float = 5.0) -> None:
        if not (self.threaded and self._thread is not None):
            return
        end = time.time() + timeout
        while self._q.unfinished_tasks and time.time() < end:
            time.sleep(0.005)

    def stats(self) -> dict[str, Any]:
        return {"kind": "inproc", "threaded": self.threaded, "published": self.published,
                "delivered": self.delivered, "handler_errors": self.handler_errors,
                "queued": self._q.qsize() if self.threaded else len(self._pending)}
