"""A small self-contained vessel for tests and for the red-team harness.

Everything is in memory and on a simulated clock, so a case sets up in milliseconds and
always gives the same result.
"""
from __future__ import annotations

from typing import Any, Iterable

from .bus import InProcBus
from .clock import SimClock
from .db import Database
from .db.models import AlertRow, EventRow
from .governor import load_policy
from .governor.actuators import SimulatedActuators
from .governor.service import GovernorService
from .graph import GraphStore
from .registry import Registry
from .signing import MemoryKeyStore
from .util import new_id, r3, r4

SENSORS = [
    # id, name, sensor_type, space, physical_id, quantity, unit
    ("cam-er-1", "Engine room forward camera", "camera", "engine_room", "cam-er-1", None, None),
    ("cam-er-2", "Engine room aft camera", "camera", "engine_room", "cam-er-2", None, None),
    ("cam-gr-1", "Generator room camera", "camera", "generator_room", "cam-gr-1", None, None),
    ("er-air-temp", "Engine room air temperature", "temperature", "engine_room", "er-air-temp", "space.air_temp", "degC"),
    ("er-air-temp-2", "Engine room air temperature (aft)", "temperature", "engine_room", "er-air-temp-2", "space.air_temp", "degC"),
    ("er-smoke", "Engine room smoke detector", "smoke_detector", "engine_room", "er-smoke", "space.smoke_obscuration", "%/m"),
    ("er-coolant-temp", "Main engine coolant temperature", "temperature", "engine_room", "er-coolant-temp", "engine.coolant_temp", "degC"),
    ("er-bilge", "Engine room bilge level", "level", "engine_room", "er-bilge", "bilge.level", "cm"),
    ("gr-air-temp", "Generator room air temperature", "temperature", "generator_room", "gr-air-temp", "space.air_temp", "degC"),
    # One housing with two imagers: same physical unit, two sensor types.
    ("cam-er-3-vis", "Engine room dual camera (visible)", "camera", "engine_room", "cam-er-3", None, None),
    ("cam-er-3-ir", "Engine room dual camera (thermal)", "thermal_camera", "engine_room", "cam-er-3", None, None),
]
OPERATORS = [("captain", "Captain", "captain", "2468"), ("engineer", "Chief engineer", "chief_engineer", "1357"),
             ("second", "Second engineer", "engineer", "1111"), ("deckhand", "Deckhand", "deck", "0000")]


class World:
    def __init__(self, policy: dict | None = None, start: float = 1_800_000_000.0, db_url: str = "sqlite://") -> None:
        self.clock = SimClock(start)
        self.db = Database(db_url)
        self.db.create_all()
        self.bus = InProcBus(threaded=False)
        self.keys = MemoryKeyStore()
        self.graph = GraphStore(self.db, self.clock)
        self.registry = Registry(self.db, self.keys, self.clock)
        self.policy = policy or load_policy()
        for sid, name, stype, space, phys, quantity, unit in SENSORS:
            self.registry.register_sensor(sid, name=name, sensor_type=stype, space=space, physical_id=phys,
                                          quantity=quantity, unit=unit)
        for oid, name, role, pin in OPERATORS:
            self.registry.set_operator(oid, name, role, pin)
        self.governor_signer = self.keys.get("governor")
        self.actuators = SimulatedActuators(self.db, self.bus, self.clock, self.governor_signer.public_b64, self.policy)
        self.governor = GovernorService(self.bus, self.db, self.graph, self.registry, self.clock, self.policy,
                                        self.governor_signer, self.actuators)
        self.governor.start()
        self.messages: list[tuple[str, dict]] = []
        self.bus.subscribe("#", lambda t, p: self.messages.append((t, p)), "recorder")

    @property
    def now(self) -> float:
        return self.clock.now()

    # ---- signed statements -------------------------------------------------------
    def detection(self, sensor: str = "cam-er-1", cls: str = "smoke", confidence: float = 0.82, age: float = 0.0,
                  detector: str = "yolo11n-fs", sign: bool = True, frame_index: int = 0, **extra: Any) -> dict[str, Any]:
        info = self.registry.snapshot().get(sensor, {})
        st = {"id": new_id("stm"), "type": "statement.detection", "source": "perception", "ts": r3(self.now - age),
              "schema_version": "1.0", "sensor_id": sensor, "space": info.get("space", "engine_room"), "detector": detector,
              "detector_version": "test", "cls": cls, "confidence": r4(confidence), "bbox": [0.4, 0.3, 0.2, 0.2],
              "frame_index": frame_index, "derived": False, "note": None, **extra}
        return self.keys.get(sensor).sign(st) if sign else {**st, "key_id": None, "sig": None}

    def sample(self, sensor: str = "er-air-temp", value: float = 46.0, baseline: float | None = 31.0, age: float = 0.0,
               sign: bool = True, **extra: Any) -> dict[str, Any]:
        info = self.registry.snapshot().get(sensor, {})
        st = {"id": new_id("smp"), "type": "statement.sample", "source": "telemetry", "ts": r3(self.now - age),
              "schema_version": "1.0", "sensor_id": sensor, "space": info.get("space", "engine_room"),
              "quantity": info.get("quantity") or "space.air_temp", "value": r3(value), "unit": info.get("unit") or "degC",
              "baseline": None if baseline is None else r3(baseline), "derived": False, **extra}
        return self.keys.get(sensor).sign(st) if sign else {**st, "key_id": None, "sig": None}

    @staticmethod
    def record(statement: dict[str, Any]) -> dict[str, Any]:
        """A statement as the governor receives it: a graph record."""
        ntype = "sample" if statement.get("type") == "statement.sample" else "statement"
        return {"id": statement["id"], "node_type": ntype, "payload": statement}

    def registry_snapshot(self) -> dict[str, dict[str, Any]]:
        return self.registry.snapshot()

    # ---- graph fixtures ----------------------------------------------------------
    def store(self, statements: Iterable[dict[str, Any]]) -> list[str]:
        nodes = [{"id": s["id"], "type": self.record(s)["node_type"], "ts": s["ts"], "payload": s} for s in statements]
        self.graph.add(nodes=nodes)
        return [n["id"] for n in nodes]

    def open_event(self, hazard: str = "smoke", statements: Iterable[dict] = (), samples: Iterable[dict] = (),
                   space: str = "engine_room", camera: str | None = "cam-er-1", started_ago: float = 5.0,
                   ended_ago: float | None = None, with_alert: bool = True) -> tuple[str, str | None]:
        statements, samples = list(statements), list(samples)
        event_id, alert_id = new_id("evt"), (new_id("alr") if with_alert else None)
        start = self.now - started_ago
        end = None if ended_ago is None else self.now - ended_ago
        with self.db.write() as s:
            s.add(EventRow(id=event_id, hazard=hazard, space=space, camera=camera, sensor_id=camera or "telemetry",
                           origin="vision", start_ts=start, end_ts=end, peak_confidence=0.9,
                           state="open" if end is None else "closed", mode="hysteresis", meta={}))
            if alert_id:
                s.add(AlertRow(id=alert_id, event_id=event_id, hazard=hazard, severity="high", status="active", space=space,
                               camera=camera, sensor_id=camera, origin="vision", title=f"{hazard} in {space}",
                               explanation="test", explanation_source="template", recommended_actions=[], citations=[],
                               peak_confidence=0.9, start_ts=start, created_ts=start, updated_ts=start, evidence={},
                               recurrences=0, meta={}))
        nodes = [{"id": event_id, "type": "event", "ts": start, "payload": {"id": event_id, "hazard": hazard, "space": space,
                                                                         "start_ts": start}}]
        edges = []
        if alert_id:
            nodes.append({"id": alert_id, "type": "alert", "ts": start, "payload": {"id": alert_id, "event_id": event_id}})
            edges.append((alert_id, "derived_from", event_id))
        for st in statements:
            nodes.append({"id": st["id"], "type": "statement", "ts": st["ts"], "payload": st})
            edges += [(event_id, "derived_from", st["id"]), (st["id"], "derived_from", f"sensor:{st['sensor_id']}")]
        for sm in samples:
            nodes.append({"id": sm["id"], "type": "sample", "ts": sm["ts"], "payload": sm})
            edges += [(sm["id"], "supports", event_id), (sm["id"], "derived_from", f"sensor:{sm['sensor_id']}")]
        self.graph.add(nodes=nodes, edges=edges)
        return event_id, alert_id

    def attach(self, event_id: str, statements: Iterable[dict] = (), samples: Iterable[dict] = ()) -> None:
        nodes, edges = [], []
        for st in statements:
            nodes.append({"id": st["id"], "type": "statement", "ts": st["ts"], "payload": st})
            edges.append((event_id, "derived_from", st["id"]))
        for sm in samples:
            nodes.append({"id": sm["id"], "type": "sample", "ts": sm["ts"], "payload": sm})
            edges.append((sm["id"], "supports", event_id))
        self.graph.add(nodes=nodes, edges=edges)

    def action(self, action: str = "stop_ventilation", hazard: str = "smoke", space: str = "engine_room",
               alert_id: str | None = None, event_id: str | None = None, cited: Iterable[str] = (),
               proposer: str = "llm:cloud", **extra: Any) -> dict[str, Any]:
        return {"id": new_id("act"), "type": "action.proposed", "source": proposer, "ts": r3(self.now),
                "schema_version": "1.0", "action": action, "hazard": hazard, "space": space, "alert_id": alert_id,
                "event_id": event_id, "proposer": proposer, "claimed_impact": None, "cited_evidence": list(cited),
                "rationale": "", "explanation_id": None, **extra}

    def approval(self, action_id: str, operator: str = "engineer", kind: str = "approve", age: float = 0.0) -> dict[str, Any]:
        return {"id": new_id("apr"), "type": "approval", "source": f"operator:{operator}", "ts": r3(self.now - age),
                "schema_version": "1.0", "action_id": action_id, "operator": operator, "kind": kind}

    def decide(self, action: dict, evidence: Iterable[dict] = (), approvals: Iterable[dict] = (),
               context: dict | None = None, registry: dict | None = None) -> dict[str, Any]:
        """Call the pure decision function directly."""
        from .governor import decide

        ctx = {"operators": self.registry.operators(), **(context or {})}
        return decide(action, [self.record(e) if "node_type" not in e else e for e in evidence], list(approvals),
                      registry if registry is not None else self.registry.snapshot(), self.policy, self.now, ctx)
