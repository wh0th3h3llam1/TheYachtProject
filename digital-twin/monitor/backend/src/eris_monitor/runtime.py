"""Wiring: build every service from the settings and run them together in one process.

Services talk only through the bus, so the same objects run here in one process or split
across containers with ``YW_BUS=mqtt``. One housekeeping thread ticks the services about
once a second (camera loss, event silence, approval expiry, write retries).
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any

from .alerts import load_alarm_policy
from .alerts.service import AlertService
from .bus import make_bus
from .clock import SystemClock
from .config import Settings, load_settings
from .db import Database
from .db.models import TelemetryRow
from .events import EventProcessor
from .evidence import EvidenceWorker
from .footage import LIVE, SIMULATED_ENGINE, FootageCatalogue, describe_source
from .governor import load_policy
from .governor.actuators import SimulatedActuators
from .governor.service import GovernorService
from .graph import GraphStore
from .graph.builder import ProvenanceService
from .llm import Analyst
from .llm.qa import Answerer
from .mlops.drift import DriftMonitor
from .perception import PerceptionService, load_models, make_buffer
from .registry import Registry, load_vessel, provision
from .schemas import T_ACTUATOR
from .signing import KeyStore
from .sync import SyncService
from .telemetry.service import TelemetryService
from .telemetry.simulator import EngineRoomSim

log = logging.getLogger("eris_monitor")


class Runtime:
    def __init__(self, settings: Settings | None = None, commission_s: float = 1800.0, with_cameras: bool = True,
                 with_models: bool = True) -> None:
        s = self.settings = settings or load_settings()
        s.ensure_dirs()
        self.clock = SystemClock()
        self.db = Database(s.database_url)
        self.db.ensure_schema()     # empty: create + stamp; older database: migrate in place (Alembic)
        self.bus = make_bus(s)
        self.keys = KeyStore(s.keys_dir)
        self.graph = GraphStore(self.db, self.clock)
        self.registry = Registry(self.db, self.keys, self.clock)
        self.vessel = load_vessel(s.vessel_file)
        provision(self.vessel, self.registry, self.graph)
        self.policy = load_policy(s.policy_file)
        self.alarm_policy = load_alarm_policy(s.alert_policy_file)
        if with_models:   # a detector calibrated on separate video clips brings its own alarm thresholds
            from .perception.models import apply_detector_thresholds, detector_thresholds
            apply_detector_thresholds(self.alarm_policy, detector_thresholds(s.models_dir))

        # In demo mode the simulated engine holds its load. Left to wander (a new set-point every 3 to 15 min), the
        # first big change in a fresh run reaches the room air before the detector has learned how the air follows
        # the load, and an "unusual air temperature" shows on a screen that should be calm (seen 2026-12-06).
        self.sim = EngineRoomSim(self.vessel.sensors, seed=1, wander=not s.demo_mode)
        self.telemetry = TelemetryService(self.bus, self.clock, self.keys, self.vessel.sensors, sim=self.sim,
                                          store=self._store_sample)
        self.actuators = SimulatedActuators(self.db, self.bus, self.clock, self.keys.get("governor").public_b64, self.policy)
        self.governor = GovernorService(self.bus, self.db, self.graph, self.registry, self.clock, self.policy,
                                        self.keys.get("governor"), self.actuators, telemetry_ok=self.telemetry.telemetry_ok)
        self.events = EventProcessor(self.bus, self.alarm_policy)
        self.perception = None
        self.catalogue = FootageCatalogue(s.root)
        self.active_scenario: dict[str, Any] | None = None     # the demo scenario started last, until "reset"
        self.alerts = AlertService(self.bus, self.db, self.clock, self.alarm_policy, vessel=self.vessel, registry=self.registry,
                                   source_of=self.source_of, limits=self.telemetry.policy.get("alarm_limits"),
                                   other_faults=self.system_faults)
        self.provenance = ProvenanceService(self.bus, self.graph, self.registry, self.clock, self.policy)
        self.buffer = make_buffer(s)
        # Two threads per model session: with every core per session, four sessions thrash (measured 1.96 s per frame).
        models = load_models(s.models_dir, threads=2) if with_models else None
        self.perception = PerceptionService(self.bus, self.clock, self.keys, self.vessel, s, self.buffer, models=models) \
            if with_cameras else None
        self.evidence = EvidenceWorker(self.bus, self.buffer, self.clock, s.evidence_dir, self.vessel)
        self.analyst = Analyst(self.bus, self.clock, s, self.alarm_policy)
        self.qa = Answerer(self)    # read-only question and answer over the passages and live state (POST /api/ask)
        # Shore copy: always queues to the outbox table; sends only when shore_url is set (no network otherwise).
        self.sync = SyncService(self.bus, self.db, self.clock, s.shore_url, batch=s.sync_batch, max_rows=s.sync_max_rows,
                                max_age_s=s.sync_max_age_days * 86400.0, vessel=self.vessel.name, timeout_s=s.sync_timeout_s)
        self.drift = DriftMonitor(self.bus)
        self.commission_s = commission_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.started_ts: float | None = None

    def _store_sample(self, sensor_id: str, ts: float, value: float) -> None:
        with self.db.write() as s:
            s.add(TelemetryRow(sensor_id=sensor_id, ts=ts, value=value))

    def _on_actuator(self, topic: str, msg: dict[str, Any]) -> None:
        # The simulated actuators act on the simulated machine, so an allowed action has a visible effect.
        self.sim.command(msg.get("action", ""), msg.get("space"))

    def start(self) -> "Runtime":
        s = self.settings
        self.bus.start()
        for svc in (self.provenance, self.events, self.alerts, self.governor, self.evidence, self.analyst, self.sync,
                    self.drift):
            svc.start()
        self.bus.subscribe(T_ACTUATOR, self._on_actuator, "runtime.actuators")
        # The screen must start NORMAL. Alarms left open by an earlier run are closed as tests by system:restart
        # before anything can raise or escalate. On this vessel every source is a demonstration (engine model,
        # recordings, drawn scenes), so in demo mode all of them are closed. With demo_mode off (a vessel with live
        # cameras and sensors) only those that came from a recording or a simulation are closed: an alarm from a
        # live source is kept, still open, for the crew to deal with.
        self.alerts.close_open("system:restart", "Left open by an earlier run; closed at start-up.",
                               keep_live=not s.demo_mode)
        log.info("commissioning telemetry on %.0f s of simulated normal running", self.commission_s)
        self.telemetry.commission(self.commission_s)
        self.telemetry.start()
        if self.perception is not None:
            self.perception.start()
        self.started_ts = self.clock.now()
        self._thread = threading.Thread(target=self._housekeeping, name="housekeeping", daemon=True)
        self._thread.start()
        return self

    def _retention(self) -> None:
        """Every 10 minutes: enforce the evidence retention period and size budget (open alarms are kept)."""
        import time as _t
        if _t.monotonic() - getattr(self, "_retention_at", -1e9) < 600:
            return
        self._retention_at = _t.monotonic()
        protected = {a["id"] for a in self.alerts.list(limit=500) if a.get("status") != "resolved"}
        self.evidence.prune(_t.time(), self.settings.retention_days * 86400.0, self.settings.evidence_max_mb * 1_000_000, protected)

    def _housekeeping(self) -> None:
        while not self._stop.wait(1.0):
            now = self.clock.now()
            for name, fn in (("events", lambda: self.events.tick(now)), ("alerts", self.alerts.tick),
                             ("governor", self.governor.tick), ("provenance", self.provenance.tick),
                             ("retention", self._retention)):
                # perception ticks itself in its own supervisor thread; ticking it here too raced on camera health
                try:
                    fn()
                except Exception:
                    log.exception("housekeeping: %s failed", name)

    def stop(self) -> None:
        self._stop.set()
        self.telemetry.stop()
        if self.perception is not None:
            self.perception.stop()
        self.analyst.stop()
        self.sync.stop()
        self.bus.stop()
        self.db.dispose()

    # ---- provenance: live, recording or simulated -------------------------------------------------
    def source_of(self, camera: str | None, sensor_id: str | None, legacy: bool = False) -> dict[str, Any]:
        """What a camera or sensor is showing: ``{"kind": "live"|"recording"|"simulated", "title": ...}``.

        A camera playing a file is a recording (title from the footage catalogue, else the file name); the drawn
        scene and the engine model are simulated; an RTSP/USB camera or a real gateway is live. ``legacy`` is for
        alerts raised before the source was recorded: the kind of the camera's vessel.yaml source, no title."""
        if camera:
            if self.perception is not None and camera in self.perception.cameras:
                src = self.perception.source_info(camera, default=legacy)
            else:
                spec = self.vessel.camera(camera)
                if spec is None:
                    return dict(LIVE)
                kind = spec.get("kind") or ("thermal" if spec.get("sensor_type") == "thermal_camera" else "rgb")
                src = describe_source(spec.get("source"), kind, self.catalogue)
            return {"kind": src["kind"], "title": None} if legacy else src
        if sensor_id and self.vessel.sensor(sensor_id) is not None:
            return dict(SIMULATED_ENGINE) if self.telemetry.sim is not None else dict(LIVE)
        return dict(LIVE)       # the system itself (for instance a failed evidence check)

    def system_faults(self) -> list[dict[str, Any]]:
        """Faults that are not alerts. Today one: the telemetry gateway has gone silent."""
        t, now = self.telemetry, self.clock.now()
        silent_s = float(t.policy.get("gateway_silent_s", 5))
        since = t.last_any if t.last_any is not None else self.started_ts
        if since is None or now - since < silent_s:
            return []
        return [{"alert_id": None, "text": "Engine sensors are not reporting.", "since_ts": since, "acknowledged": False,
                 "hazard": "telemetry_loss", "device_id": "telemetry", "kind": "system", "space": None,
                 "source": dict(SIMULATED_ENGINE) if t.sim is not None else dict(LIVE)}]

    def system(self) -> dict[str, Any]:
        now = self.clock.now()
        return {"vessel": self.vessel.name, "demo_mode": bool(self.settings.demo_mode),
                "active_scenario": self.active_scenario, "uptime_s": round(now - (self.started_ts or now)), "database": self.db.ping(),
                "bus": self.bus.stats(), "telemetry_ok": self.telemetry.telemetry_ok(),
                "models": self.perception.models.info() if self.perception else None,
                "alerts": self.alerts.counts(), "graph": self.graph.counts(), "governor": dict(self.governor.counts),
                "llm": self.analyst.status(), "policy_version": self.policy.get("version")}


def ensure_root(path: Path) -> Path:
    return path
