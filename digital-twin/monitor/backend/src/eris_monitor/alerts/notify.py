"""Off-console notification for alarms nobody has acknowledged.

The console beeps, but a closed laptop or a sleeping tablet does not. If NOTIFY_URL is set (an ntfy.sh topic URL or a
self-hosted ntfy server on the boat network), alarm titles are pushed there; phones subscribed to the topic get them.
Sending happens on a short-lived thread so the alarm path never waits for the network. Only the alert title, space
and priority are sent: no images, no sensor data.
"""
from __future__ import annotations

import logging
import os
import threading
import urllib.request

log = logging.getLogger(__name__)


class Notifier:
    def __init__(self, url: str | None = None) -> None:
        self.url = url if url is not None else os.environ.get("NOTIFY_URL", "")
        self.sent = 0
        self.failed = 0

    @property
    def enabled(self) -> bool:
        return bool(self.url)

    def send(self, title: str, body: str, priority: str = "high") -> None:
        if not self.url:
            return

        def go() -> None:
            try:
                req = urllib.request.Request(self.url, data=body.encode("utf-8"), method="POST",
                                             headers={"Title": title.encode("ascii", "replace").decode(), "Priority": priority,
                                                      "Tags": "rotating_light"})
                urllib.request.urlopen(req, timeout=10).close()
                self.sent += 1
            except Exception as exc:  # noqa: BLE001 - a failed push must never touch the alarm path
                self.failed += 1
                log.warning("notification not delivered: %s", exc)

        threading.Thread(target=go, name="notify", daemon=True).start()
