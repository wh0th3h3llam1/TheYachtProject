"""Injectable time source.

Services never call ``time.time()`` directly. Live runs use :class:`SystemClock`; tests and
the replay harness use :class:`SimClock`, which only moves when told to, so a ten-minute clip
can be scored in seconds and every run gives the same result.
"""
from __future__ import annotations

import threading
import time


class Clock:
    def now(self) -> float:  # epoch seconds, UTC
        raise NotImplementedError

    def sleep(self, seconds: float) -> None:
        raise NotImplementedError

    def perf(self) -> float:
        """Monotonic seconds for measuring durations."""
        return time.perf_counter()


class SystemClock(Clock):
    def now(self) -> float:
        return time.time()

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)


class SimClock(Clock):
    def __init__(self, start: float = 1_800_000_000.0) -> None:
        self._t = float(start)
        self._lock = threading.Lock()

    def now(self) -> float:
        with self._lock:
            return self._t

    def set(self, t: float) -> None:
        with self._lock:
            self._t = max(self._t, float(t))

    def advance(self, seconds: float) -> float:
        with self._lock:
            self._t += float(seconds)
            return self._t

    def sleep(self, seconds: float) -> None:
        self.advance(max(0.0, seconds))

    def perf(self) -> float:
        return self.now()
