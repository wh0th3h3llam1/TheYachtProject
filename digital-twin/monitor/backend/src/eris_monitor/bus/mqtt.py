"""MQTT transport (Mosquitto) for the multi-container deployment.

Payloads are JSON. Alarm-path topics use QoS 1 so a short broker hiccup does not lose an
event; high-rate topics (frames, telemetry, heartbeats) use QoS 0. Messages arrive on the
network thread and are handed to one dispatcher thread, so handlers run one at a time in
arrival order exactly as they do on the in-process bus.
"""
from __future__ import annotations

import json
import logging
import queue
import threading
import time
from typing import Any

from .base import Bus, Handler, topic_matches

log = logging.getLogger("eris_monitor.bus.mqtt")
QOS0_PREFIXES = ("perception/", "telemetry/", "health/")


class MqttBus(Bus):
    def __init__(self, host: str, port: int, client_id: str = "eris_monitor") -> None:
        import paho.mqtt.client as mqtt

        self.host, self.port = host, port
        self._subs: list[tuple[str, Handler, str]] = []
        self._q: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._connected = threading.Event()
        self.published = self.delivered = self.handler_errors = 0
        self._client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"{client_id}-{int(time.time() * 1000) % 100000}")
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_message = self._on_message
        self._client.reconnect_delay_set(min_delay=1, max_delay=10)

    @property
    def connected(self) -> bool:
        return self._connected.is_set()

    def _on_connect(self, client, userdata, flags, reason_code, properties=None) -> None:
        self._connected.set()
        for pattern, _, _ in self._subs:
            client.subscribe(pattern, qos=1)
        log.info("connected to mqtt://%s:%s", self.host, self.port)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None) -> None:
        self._connected.clear()
        log.warning("mqtt disconnected (%s); reconnecting", reason_code)

    def _on_message(self, client, userdata, msg) -> None:
        try:
            self._q.put((msg.topic, json.loads(msg.payload.decode("utf-8"))))
        except (ValueError, UnicodeDecodeError):
            log.warning("dropped a non-JSON message on %s", msg.topic)

    def subscribe(self, pattern: str, handler: Handler, name: str = "") -> None:
        self._subs.append((pattern, handler, name or getattr(handler, "__qualname__", "handler")))
        if self.connected:
            self._client.subscribe(pattern, qos=1)

    def publish(self, topic: str, payload: dict[str, Any]) -> None:
        self.published += 1
        qos = 0 if topic.startswith(QOS0_PREFIXES) else 1
        self._client.publish(topic, json.dumps(payload, separators=(",", ":")), qos=qos)

    def start(self) -> None:
        if self._thread is not None:
            return
        self._client.connect_async(self.host, self.port, keepalive=30)
        self._client.loop_start()
        self._thread = threading.Thread(target=self._run, name="mqtt-dispatch", daemon=True)
        self._thread.start()
        self._connected.wait(timeout=10)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                topic, payload = self._q.get(timeout=0.2)
            except queue.Empty:
                continue
            for pattern, handler, name in list(self._subs):
                if topic_matches(pattern, topic):
                    try:
                        handler(topic, payload)
                        self.delivered += 1
                    except Exception:
                        self.handler_errors += 1
                        log.exception("handler %s failed on %s", name, topic)
            self._q.task_done()

    def stop(self) -> None:
        self._stop.set()
        self._client.loop_stop()
        try:
            self._client.disconnect()
        except Exception:
            pass
        if self._thread:
            self._thread.join(timeout=3)
            self._thread = None

    def drain(self, timeout: float = 5.0) -> None:
        end = time.time() + timeout
        while self._q.unfinished_tasks and time.time() < end:
            time.sleep(0.01)

    def stats(self) -> dict[str, Any]:
        return {"kind": "mqtt", "host": self.host, "port": self.port, "connected": self.connected,
                "published": self.published, "delivered": self.delivered, "handler_errors": self.handler_errors}
