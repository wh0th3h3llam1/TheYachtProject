"""Provenance service: writes the record of what happened, as it happens.

It listens to the bus and adds nodes and edges to the append-only graph: the statements
that confirmed an event, the statements and telemetry samples that keep supporting it while
it lasts, the alert, the explanation and the passages it cites, and the evidence files.

Two small jobs live here because they need the graph to be up to date first:

* the *correlator* links fresh readings from other sensors in the same space to an open
  event when they independently show the same hazard (this is where a second witness comes
  from), at most once a second per sensor;
* the *rule proposer* asks the governor for the default actions for each new alert. It uses
  no model, so the basic notification still happens when every model is down.
"""
from __future__ import annotations

import logging
from collections import deque
from typing import Any

from ..db.retry import RetryQueue
from ..governor.engine import supports
from ..schemas import (T_ACTION_PROPOSED, T_ALERT_NEW, T_EVENT_CLOSED, T_EVENT_CONFIRMED, T_EVENT_SUSTAINED, T_EVIDENCE,
                       T_EXPLANATION)
from ..util import new_id, r3

log = logging.getLogger("eris_monitor.provenance")


def _kind(st: dict[str, Any]) -> str:
    return "sample" if st.get("type") == "statement.sample" else "statement"


class ProvenanceService:
    name = "provenance"

    def __init__(self, bus, graph, registry, clock, governor_policy: dict[str, Any], propose_defaults: bool = True,
                 attach_every_s: float = 1.0, lookback_s: float = 60.0, linger_s: float = 20.0) -> None:
        self.bus, self.graph, self.registry, self.clock = bus, graph, registry, clock
        self.policy = governor_policy
        self.propose_defaults = propose_defaults
        self.attach_every_s, self.lookback_s, self.linger_s = attach_every_s, lookback_s, linger_s
        self.retry = RetryQueue("provenance")
        self.open: dict[str, dict[str, Any]] = {}
        self.recent: dict[str, deque] = {}  # sensor_id -> recent statements
        self.attached = 0

    def start(self) -> None:
        b = self.bus
        b.subscribe(T_EVENT_CONFIRMED, self._on_event, "provenance.events")
        b.subscribe(T_EVENT_SUSTAINED, self._on_sustained, "provenance.sustained")
        b.subscribe(T_EVENT_CLOSED, self._on_closed, "provenance.closed")
        b.subscribe(T_ALERT_NEW, self._on_alert, "provenance.alerts")
        b.subscribe(T_EXPLANATION, self._on_explanation, "provenance.explanations")
        b.subscribe(T_EVIDENCE, self._on_evidence, "provenance.evidence")
        b.subscribe("telemetry/+", self._on_sample, "provenance.telemetry")
        b.subscribe("perception/+/detections", self._on_frame, "provenance.frames")

    def _write(self, label: str, nodes: list[dict], edges: list[tuple[str, str, str]]) -> None:
        self.retry.run(label, lambda: self.graph.add(nodes=nodes, edges=edges))

    @staticmethod
    def _stmt_node(st: dict[str, Any]) -> dict[str, Any]:
        return {"id": st["id"], "type": _kind(st), "ts": st["ts"], "payload": st}

    # ---- events ------------------------------------------------------------------
    def _on_event(self, topic: str, ev: dict[str, Any]) -> None:
        body = {k: v for k, v in ev.items() if k != "statements"}
        nodes = [{"id": ev["id"], "type": "event", "ts": ev["start_ts"], "payload": body}]
        edges: list[tuple[str, str, str]] = []
        linked = set()
        for st in ev.get("statements") or []:
            nodes.append(self._stmt_node(st))
            edges += [(ev["id"], "derived_from", st["id"]), (st["id"], "derived_from", f"sensor:{st['sensor_id']}")]
            linked.add(st["sensor_id"])
        self._write(f"event {ev['id']}", nodes, edges)
        if ev.get("origin") in ("vision", "telemetry"):
            self.open[ev["id"]] = {"hazard": ev["hazard"], "space": ev["space"], "start_ts": ev["start_ts"],
                                   "own": linked, "last": {}, "closed_ts": None}
            self._look_back(ev["id"])

    def _look_back(self, event_id: str) -> None:
        """Readings from just before the event that already showed the hazard."""
        info = self.open[event_id]
        for sensor_id, items in self.recent.items():
            if sensor_id in info["own"]:
                continue
            for st in reversed(items):
                if st["ts"] < info["start_ts"] - self.lookback_s:
                    break
                if self._try_attach(event_id, info, st):
                    break

    def _on_sustained(self, topic: str, msg: dict[str, Any]) -> None:
        st = msg.get("statement")
        if st:
            self._write(f"sustain {msg['event_id']}", [self._stmt_node(st)],
                        [(msg["event_id"], "derived_from", st["id"]), (st["id"], "derived_from", f"sensor:{st['sensor_id']}")])

    def _on_closed(self, topic: str, msg: dict[str, Any]) -> None:
        info = self.open.get(msg["event_id"])
        if info is not None:
            info["closed_ts"] = msg["end_ts"]

    # ---- correlation ---------------------------------------------------------------
    def _try_attach(self, event_id: str, info: dict[str, Any], st: dict[str, Any]) -> bool:
        reg = self.registry.snapshot().get(st.get("sensor_id"))
        if reg is None or reg["space"] != info["space"]:
            return False
        ok, _, _ = supports(self.policy, info["hazard"], reg["sensor_type"], st)
        if not ok:
            return False
        last = info["last"].get(st["sensor_id"])
        if last is not None and st["ts"] - last < self.attach_every_s - 1e-6:
            return False
        info["last"][st["sensor_id"]] = st["ts"]
        self.attached += 1
        self._write(f"support {event_id}", [self._stmt_node(st)],
                    [(st["id"], "supports", event_id), (st["id"], "derived_from", f"sensor:{st['sensor_id']}")])
        return True

    def _offer(self, st: dict[str, Any]) -> None:
        self.recent.setdefault(st["sensor_id"], deque(maxlen=90)).append(st)
        now = st["ts"]
        for event_id, info in list(self.open.items()):
            if info["closed_ts"] is not None and now - info["closed_ts"] > self.linger_s:
                del self.open[event_id]
                continue
            if st["sensor_id"] in info["own"]:
                continue
            self._try_attach(event_id, info, st)

    def _on_sample(self, topic: str, st: dict[str, Any]) -> None:
        if st.get("type") == "statement.sample":
            self._offer(st)

    def _on_frame(self, topic: str, msg: dict[str, Any]) -> None:
        for st in msg.get("statements") or []:
            if st.get("cls") != "person":
                self._offer(st)

    # ---- alerts, explanations, evidence ----------------------------------------------
    def _on_alert(self, topic: str, alert: dict[str, Any]) -> None:
        body = {k: alert[k] for k in ("id", "event_id", "hazard", "severity", "space", "camera", "sensor_id", "origin",
                                      "title", "explanation", "explanation_source", "peak_confidence", "start_ts",
                                      "created_ts") if k in alert}
        self._write(f"alert {alert['id']}", [{"id": alert["id"], "type": "alert", "ts": alert["created_ts"], "payload": body}],
                    [(alert["id"], "derived_from", alert["event_id"])])
        if not self.propose_defaults:
            return
        defaults = self.policy.get("default_actions") or {}
        for name in defaults.get(alert["hazard"], defaults.get("*", [])):
            self.bus.publish(T_ACTION_PROPOSED, {
                "id": new_id("act"), "type": "action.proposed", "source": "rule", "ts": r3(self.clock.now()),
                "schema_version": "1.0", "action": name, "hazard": alert["hazard"], "space": alert["space"],
                "alert_id": alert["id"], "event_id": alert["event_id"], "proposer": "rule", "claimed_impact": None,
                "cited_evidence": [], "rationale": "Default response to a new alert.", "explanation_id": None})

    def _on_explanation(self, topic: str, msg: dict[str, Any]) -> None:
        nodes = [{"id": msg["id"], "type": "explanation", "ts": msg["ts"], "payload": msg}]
        edges = [(msg["id"], "derived_from", msg["alert_id"])]
        edges += [(msg["id"], "refers_to", f"passage:{c['id']}") for c in msg.get("citations") or [] if c.get("id")]
        self._write(f"explanation {msg['id']}", nodes, edges)

    def _on_evidence(self, topic: str, msg: dict[str, Any]) -> None:
        node_id = f"evidence:{msg['event_id']}:{msg.get('kind', 'media')}"
        self._write(f"evidence {msg['event_id']}",
                    [{"id": node_id, "type": "evidence", "ts": msg["ts"], "payload": msg}],
                    [(node_id, "derived_from", msg["event_id"])])

    def tick(self) -> int:
        return self.retry.flush()
