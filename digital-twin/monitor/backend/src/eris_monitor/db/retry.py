"""Keep working when storage does not.

``RetryQueue.run`` tries a write. If storage fails the write is kept in memory, in order,
and tried again on the next ``flush``. Nothing on the alarm path waits for the disk.
"""
from __future__ import annotations

import logging
import threading
from collections import deque
from typing import Callable

from .session import StorageError

log = logging.getLogger("eris_monitor.db.retry")


class RetryQueue:
    def __init__(self, name: str, max_items: int = 5000) -> None:
        self.name = name
        self._items: deque[tuple[str, Callable[[], None]]] = deque(maxlen=max_items)
        self._lock = threading.RLock()
        self.failed = 0
        self.recovered = 0
        self.last_error: str | None = None

    @property
    def pending(self) -> int:
        return len(self._items)

    def run(self, label: str, fn: Callable[[], None]) -> bool:
        """Run ``fn`` now. Returns False (and queues it) if storage failed."""
        with self._lock:
            if self._items:  # keep order: never write past an older pending item
                self._items.append((label, fn))
                self.flush()
                return not any(f is fn for _, f in self._items)
            try:
                fn()
                return True
            except StorageError as exc:
                self.failed += 1
                self.last_error = str(exc)
                self._items.append((label, fn))
                log.warning("%s: storage failed for %s; queued (%d pending)", self.name, label, len(self._items))
                return False

    def flush(self) -> int:
        done = 0
        with self._lock:
            while self._items:
                label, fn = self._items[0]
                try:
                    fn()
                except StorageError as exc:
                    self.last_error = str(exc)
                    break
                self._items.popleft()
                self.recovered += 1
                done += 1
            if done:
                log.info("%s: stored %d queued write(s); %d still pending", self.name, done, len(self._items))
        return done
