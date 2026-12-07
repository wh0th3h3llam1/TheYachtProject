"""Telemetry gateway: readings in, signed samples and telemetry events out.

Each reading becomes a :class:`SampleStatement` signed with its sensor's key, carrying as its
``baseline`` the value that sensor is expected to show at the present engine load. The
governor can therefore accept "coolant 6 degC above what it should be at this load" as a
witness, and the correlator links such samples to a camera event in the same space.

Three kinds of event are raised here:

* ``limit``: a reading past its alarm limit for ``confirm_samples`` readings in a row raises
  the hazard the limit stands for (overheating, leak, low oil pressure, smoke, ...);
* ``telemetry_anomaly``: unusual for the load although inside its limits (z-score, CUSUM, or
  the readings of one machine taken together). An early warning, never a confirmed hazard;
* ``sensor_fault``: a reading that is stuck, impossible, or missing.

The source of readings is the engine-room model (:mod:`.simulator`) on this project, since no
vessel was available; on board it would be the gateway reading the engine's NMEA 2000 / Modbus
data. Nothing downstream can tell which.
"""
from __future__ import annotations

import logging
import threading
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from ..schemas import T_EVENT_CLOSED, T_EVENT_CONFIRMED, T_HEARTBEAT, T_TELEMETRY, ConfirmedEvent, topic
from ..util import new_id, r3, r4
from .detectors import ChannelMonitor, DetectorConfig, JointDetector, LoadLags, Reading
from .simulator import EngineRoomSim

log = logging.getLogger("eris_monitor.telemetry")
DEFAULT_POLICY = Path(__file__).resolve().parent / "policy.yaml"


def load_telemetry_policy(path: str | Path | None = None) -> dict[str, Any]:
    with open(path or DEFAULT_POLICY, encoding="utf-8") as f:
        return yaml.safe_load(f)


@dataclass
class Track:
    """One possible event: a sensor (or a machine) and what it would raise."""

    key: str
    hazard: str
    sensor_id: str
    space: str
    run: int = 0
    open_id: str | None = None
    start_ts: float = 0.0
    inside_since: float | None = None
    last_alert_ts: float | None = None
    last_alert_event: str | None = None
    peak: float = 0.0
    statements: list[dict] = field(default_factory=list)


class TelemetryService:
    BEFORE_FAULT_KEEP_S = 900.0

    name = "telemetry"

    def __init__(self, bus, clock, keys, sensors: list[dict[str, Any]], policy: dict[str, Any] | None = None,
                 sim: EngineRoomSim | None = None, store=None, **overrides: Any) -> None:
        self.bus, self.clock, self.keys = bus, clock, keys
        self.policy = policy or load_telemetry_policy()
        self.cfg = DetectorConfig.from_policy(self.policy, **overrides)
        self.sensors = {s["id"]: s for s in sensors if s.get("quantity")}
        self.sim = sim
        self.store = store                         # callable(sensor_id, ts, value) for the history table
        lim, sf = self.policy.get("limits") or {}, self.policy.get("sensor_fault") or {}
        self.limit_confirm, self.limit_clear_s = int(lim.get("confirm_samples", 3)), float(lim.get("clear_s", 10))
        self.limit_cooldown = float(lim.get("cooldown_s", 60))
        self.silent_s, self.fault_cooldown = float(sf.get("silent_s", 10)), float(sf.get("cooldown_s", 300))
        self.engine_of: dict[str, str] = {}
        self.load_sensor: dict[str, str] = {}     # engine -> its load sensor
        for sid, s in self.sensors.items():
            eng = str(s.get("engine") or "main") if s["quantity"].startswith(("engine.", "cooling.")) else None
            if eng:
                self.engine_of[sid] = eng
                if s["quantity"] == "engine.load":
                    self.load_sensor[eng] = sid
        self.lags = {eng: LoadLags(self.cfg.load_lags_s, self.cfg.use_load) for eng in set(self.engine_of.values()) | {"_room"}}
        alarm = self.policy.get("alarm_limits") or {}
        self.monitors = {sid: ChannelMonitor(s, self.cfg, self.lags["_room"].n, alarm.get(s["quantity"]),
                                             float(lim.get("deadband", 0.03)), float(sf.get("stuck_s", 45)),
                                             float(sf.get("stuck_factor", 5.0)))
                         for sid, s in self.sensors.items() if s["quantity"] != "engine.load"}
        groups: dict[str, list[str]] = {}
        for sid in self.monitors:
            groups.setdefault(self.engine_of.get(sid) or self.sensors[sid]["space"], []).append(sid)
        self.joint = {g: JointDetector(ids, self.cfg.joint, self.cfg.joint_quantile, self.cfg.joint_margin)
                      for g, ids in groups.items() if len(ids) >= 2}
        self.joint_run: dict[str, int] = {}
        self.tracks: dict[str, Track] = {}
        self.latest: dict[str, dict[str, Any]] = {}
        self.history: dict[str, deque] = {sid: deque(maxlen=900) for sid in self.sensors}
        self.last_seen: dict[str, float] = {}
        self.last_any: float | None = None
        self.first_ts: float | None = None
        self.last_ts: float | None = None
        self.counts = {"samples": 0, "limit": 0, "anomaly": 0, "sensor_fault": 0}
        self._last_stored: dict[str, float] = {}   # per sensor: a global counter stored only one sensor
        self.commissioned = False
        self.paused = False                       # failure injection: the gateway goes silent
        self._lock = threading.RLock()
        self._before_fault: dict[str, tuple] | None = None   # see _keep_before_fault
        self._fault_free_s = 0.0
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    # ---- commissioning ---------------------------------------------------------------------------
    def commission(self, seconds: float = 3600.0, dt: float = 1.0) -> dict[str, Any]:
        """Run the model quietly to learn what normal looks like, then fix the alarm levels.

        Nothing is published while this runs. On a vessel this is the first days of operation."""
        if self.sim is None:
            raise RuntimeError("commissioning needs a source of readings")
        self.sim.settle()
        for m in self.monitors.values():
            m.recording = True
        t = self.clock.now() - seconds
        for _ in range(int(seconds / dt)):
            t += dt
            readings = self._judge(self.sim.step(dt), t, dt)
            z = {sid: r.z for sid, r in readings.items() if not r.warming and not r.idle}
            for j in self.joint.values():
                j.collect(z)
        for m in self.monitors.values():
            m.calibrate()
        fitted = [g for g, j in self.joint.items() if j.fit()]
        self.commissioned = True
        self.last_ts = None
        return {"seconds": seconds, "joint_groups": fitted,
                "limits": {sid: {"z": round(m.z_limit, 2), "cusum": round(m.cusum_limit, 1)} for sid, m in self.monitors.items()}}

    # ---- readings ------------------------------------------------------------------------------
    def _judge(self, values: dict[str, float], ts: float, dt: float) -> dict[str, Reading]:
        phi: dict[str, np.ndarray] = {}
        loads: list[float] = []
        for eng, lag in self.lags.items():
            if eng == "_room":
                continue
            ls = self.load_sensor.get(eng)
            load = values.get(ls) if ls else None
            if load is not None:
                loads.append(load)
            phi[eng] = lag.update(load, dt)
        phi["_room"] = self.lags["_room"].update(sum(loads) / len(loads) if loads else None, dt)
        out: dict[str, Reading] = {}
        for sid, value in values.items():
            m = self.monitors.get(sid)
            if m is None:
                continue
            eng = self.engine_of.get(sid)
            load = values.get(self.load_sensor.get(eng, ""), None) if eng else None
            idle = eng is not None and load is not None and load < self.cfg.stop_below_load
            out[sid] = m.update(value, phi[eng or "_room"], ts, idle=idle)
        return out

    def ingest(self, values: dict[str, float], ts: float | None = None) -> list[dict[str, Any]]:
        """One round of readings (sensor_id -> value). Returns the signed samples published."""
        ts = self.clock.now() if ts is None else ts
        with self._lock:
            dt = 1.0 if self.last_ts is None else max(1e-3, ts - self.last_ts)
            self.last_ts = ts
            readings = self._judge(values, ts, dt)
            samples = []
            for sid, value in values.items():
                spec = self.sensors.get(sid)
                if spec is None:
                    continue
                r = readings.get(sid)
                st = {"id": new_id("smp"), "type": "statement.sample", "source": "telemetry", "ts": r3(ts),
                      "schema_version": "1.0", "sensor_id": sid, "space": spec["space"], "quantity": spec["quantity"],
                      "value": r4(value), "unit": spec.get("unit") or (self.monitors[sid].unit if sid in self.monitors else ""),
                      "baseline": None if r is None or r.expected is None or r.warming or r.idle else r4(r.expected),
                      "derived": False}
                st = self.keys.get(sid).sign(st)
                samples.append(st)
                self.last_seen[sid] = ts
                self.counts["samples"] += 1
                row = {"sensor_id": sid, "ts": r3(ts), "value": r4(value), "unit": st["unit"],
                       "state": r.state() if r else "ok"}
                if r is not None:
                    row.update(expected=None if r.expected is None else r4(r.expected), z=round(r.z, 2),
                               cusum=round(r.cusum, 1), slope_per_min=round(r.slope_per_min, 3),
                               eta_s=None if r.eta_s is None else round(r.eta_s))
                self.latest[sid] = row
                self.history[sid].append((r3(ts), r4(value), row.get("expected")))
                if self.store and ts - self._last_stored.get(sid, float("-inf")) >= float(self.policy.get("store_every_s", 10)):
                    self._last_stored[sid] = ts
                    try:
                        self.store(sid, ts, value)
                    except Exception as exc:  # the history table is not on the alarm path
                        log.debug("could not store sample: %s", exc)
                self.bus.publish(topic(T_TELEMETRY, sensor=sid), st)
            self.last_any = ts
            self.first_ts = ts if self.first_ts is None else self.first_ts
            by_id = {s["sensor_id"]: s for s in samples}
            if self.commissioned:
                self._events(readings, by_id, ts)
            return samples

    # ---- events -----------------------------------------------------------------------------
    def _track(self, key: str, hazard: str, sid: str, space: str) -> Track:
        return self.tracks.setdefault(key, Track(key, hazard, sid, space))

    def _events(self, readings: dict[str, Reading], samples: dict[str, dict], ts: float) -> None:
        a = self.policy.get("anomaly") or {}
        for sid, r in readings.items():
            m, st, space = self.monitors[sid], samples.get(sid), self.sensors[sid]["space"]
            if m.hazard:
                self._step(self._track(f"limit:{sid}", m.hazard, sid, space), bool(r.beyond), r.cleared, st, ts,
                           self.limit_confirm, self.limit_clear_s, self.limit_cooldown, 1.0, "limit",
                           self._limit_note(m, r))
            hit = (r.unusual or r.drifting) and not r.beyond and not r.idle and not r.stuck
            self._step(self._track(f"anomaly:{sid}", "telemetry_anomaly", sid, space), hit,
                       abs(r.z) < float(a.get("clear_z", 2.5)) and abs(r.cusum) < 0.5 * m.cusum_limit, st, ts,
                       int(a.get("confirm_samples", 3)) if not r.drifting else 1, float(a.get("clear_s", 30)),
                       float(a.get("cooldown_s", 120)), min(1.0, max(abs(r.z) / (2 * m.z_limit), 0.5)), "anomaly",
                       self._anomaly_note(m, r))
            self._step(self._track(f"fault:{sid}", "sensor_fault", sid, space), r.stuck or r.implausible,
                       not (r.stuck or r.implausible), st, ts, 1, 5.0, self.fault_cooldown, 1.0, "sensor_fault",
                       f"{m.name} reads {r.value:g} {m.unit}" + (f", unchanged for {r.stuck_s:.0f} s" if r.stuck else ", which is impossible"))
        z = {sid: r.z for sid, r in readings.items() if not r.warming and not r.idle and not r.stuck}
        for g, j in self.joint.items():
            res = j.score(z)
            if res is None:
                continue
            score, parts = res
            top = sorted(parts, key=lambda k: -abs(parts[k]))[:2]
            # The joint test is for shifts no single reading shows. When one reading is already unusual or past its
            # limit, that reading's own event says it; a joint event as well would be filed under whichever sensor
            # the joint score happens to weigh most (seen: a rising bilge shown as "unusual air temperature").
            alone = any(readings[i].beyond or readings[i].unusual or readings[i].drifting for i in j.ids if i in readings)
            hit = score > j.threshold and not alone
            sid = top[0]
            track = self._track(f"joint:{g}", "telemetry_anomaly", sid, self.sensors[sid]["space"])
            if not track.open_id:          # a new joint event names the reading most out of line now
                track.sensor_id, track.space = sid, self.sensors[sid]["space"]
            self._step(track, hit,
                       score < 0.5 * j.threshold, samples.get(sid), ts, int(a.get("joint_confirm_samples", 5)),
                       float(a.get("clear_s", 30)), float(a.get("cooldown_s", 120)), min(1.0, 0.5 + score / (4 * j.threshold)),
                       "joint", f"the readings of {g} do not fit together as they do in normal running "
                                f"(score {score:.0f}, limit {j.threshold:.0f}; most unusual: "
                                + ", ".join(self.monitors[i].name for i in top) + ")")

    def _limit_note(self, m: ChannelMonitor, r: Reading) -> str:
        lim = m.above if r.beyond == "above" or (r.beyond is None and m.above is not None) else m.below
        side = "above" if lim == m.above else "below"
        exp = "" if r.expected is None else f", expected {r.expected:.4g} at this load"
        return f"{m.name} at {r.value:g} {m.unit}, {side} its limit of {lim:g}{exp}"

    def _anomaly_note(self, m: ChannelMonitor, r: Reading) -> str:
        how = f"{abs(r.z):.1f} standard deviations {'above' if r.z > 0 else 'below'} what is normal" if r.unusual else \
            f"drifting {'above' if r.cusum > 0 else 'below'} what is normal for some time"
        eta = f"; at this rate it reaches its alarm limit in {r.eta_s / 60:.0f} min" if r.eta_s else ""
        exp = "" if r.expected is None else f" (expected {r.expected:.4g} {m.unit} at this load)"
        return f"{m.name} at {r.value:g} {m.unit}, {how}{exp}{eta}"

    def _step(self, t: Track, hit: bool, clear: bool, st: dict | None, ts: float, confirm: int, clear_s: float,
              cooldown: float, conf: float, mode: str, note: str) -> None:
        if t.open_id is None:
            t.run = t.run + 1 if hit else 0
            if hit and st is not None:
                t.statements = (t.statements + [st])[-6:]
            if t.run >= confirm and (t.statements or mode == "sensor_fault"):
                within = t.last_alert_event if t.last_alert_ts is not None and ts - t.last_alert_ts < cooldown else None
                t.open_id, t.start_ts, t.inside_since, t.peak = new_id("evt"), t.statements[0]["ts"] if t.statements else ts, None, conf
                if within is None:
                    t.last_alert_ts, t.last_alert_event = ts, t.open_id
                ev = ConfirmedEvent(id=t.open_id, source="telemetry", ts=r3(ts), hazard=t.hazard, space=t.space, camera=None,
                                    sensor_id=t.sensor_id, origin="telemetry", start_ts=r3(t.start_ts), peak_confidence=r4(conf),
                                    peak_statement_id=t.statements[-1]["id"] if t.statements else None, statement_ids=[s["id"] for s in t.statements],
                                    statements=list(t.statements), mode=mode, detectors=[f"telemetry.{mode}"],
                                    within_cooldown_of=within, note=note)
                self.counts["limit" if mode == "limit" else "sensor_fault" if mode == "sensor_fault" else "anomaly"] += 1
                log.warning("telemetry %s: %s", t.hazard, note)
                self.bus.publish(T_EVENT_CONFIRMED, ev.model_dump())
                t.run, t.statements = 0, []
            return
        t.peak = max(t.peak, conf if hit else 0.0)
        if clear:
            t.inside_since = ts if t.inside_since is None else t.inside_since
            if ts - t.inside_since >= clear_s:
                self._close(t, ts, "reading back to normal")
        else:
            t.inside_since = None

    def _close(self, t: Track, ts: float, note: str) -> None:
        self.bus.publish(T_EVENT_CLOSED, {"event_id": t.open_id, "ts": r3(ts), "end_ts": r3(ts), "camera": None,
                                          "space": t.space, "hazard": t.hazard, "peak_confidence": r4(t.peak),
                                          "duration_s": r3(ts - t.start_ts), "note": note})
        t.open_id, t.inside_since, t.run, t.statements = None, None, 0, []

    # ---- health ---------------------------------------------------------------------------------
    def telemetry_ok(self) -> bool:
        """Is the gateway delivering? The governor asks before it counts on a second witness."""
        now = self.clock.now()
        return self.last_any is not None and now - self.last_any < float(self.policy.get("gateway_silent_s", 5))

    def tick(self, now: float | None = None) -> None:
        now = self.clock.now() if now is None else now
        with self._lock:
            if self.first_ts is None or self.paused:
                silent = []        # a silent gateway is reported as such, not as every sensor failing
            else:
                silent = [sid for sid in self.monitors if now - self.last_seen.get(sid, self.first_ts) >= self.silent_s]
            for sid in silent:
                t = self._track(f"fault:{sid}", "sensor_fault", sid, self.sensors[sid]["space"])
                if t.open_id is None and (t.last_alert_ts is None or now - t.last_alert_ts >= self.fault_cooldown):
                    since = self.last_seen.get(sid, self.first_ts)
                    t.statements = []
                    self._step(t, True, False, None, now, 1, 5.0, self.fault_cooldown, 1.0, "sensor_fault",
                               f"{self.monitors[sid].name} has sent nothing for {now - since:.0f} s")
            for sid, seen in self.last_seen.items():
                t = self.tracks.get(f"fault:{sid}")
                last = self.monitors[sid].last if sid in self.monitors else None
                if t is not None and t.open_id and now - seen < 2.0 and not (last and last.stuck):
                    self._step(t, False, True, None, now, 1, 5.0, self.fault_cooldown, 0.0, "sensor_fault", "")
        self.bus.publish(topic(T_HEARTBEAT, service=self.name), {
            "id": new_id("hb"), "type": "heartbeat", "source": self.name, "ts": r3(now), "schema_version": "1.0",
            "service": self.name, "status": "ok" if self.telemetry_ok() else "degraded",
            "detail": {"sensors": len(self.sensors), "commissioned": self.commissioned, **self.counts}})

    # ---- running on its own ---------------------------------------------------------------------
    def step(self, dt: float = 1.0) -> list[dict[str, Any]]:
        if self.sim is None:
            return []
        with self._lock:       # one round at a time: restore_normal() must not land between the model and its judges
            self._keep_before_fault(dt)
            values = self.sim.step(dt)
            return [] if self.paused else self.ingest(values)

    def _keep_before_fault(self, dt: float) -> None:
        """Simulator only. When a simulated fault starts, keep a copy of what each sensor's model had learned up
        to then, so that a demo reset can put it back. The copy is dropped once the simulator has been free of
        faults for ``BEFORE_FAULT_KEEP_S``; by then the models have settled by themselves."""
        if self.sim.faults:
            self._fault_free_s = 0.0
            if self._before_fault is None:
                self._before_fault = {sid: m.snapshot() for sid, m in self.monitors.items()}
                # and the engine load the models knew then: the room air settles at a level set by the load, so a
                # reset at another load would leave the air reading "unusual" against what was learned
                self._before_fault_loads = {name: e.load_set for name, e in self.sim.engines.items()}
        elif self._before_fault is not None:
            self._fault_free_s += dt
            if self._fault_free_s >= self.BEFORE_FAULT_KEEP_S:
                self._before_fault = self._before_fault_loads = None

    def restore_normal(self) -> None:
        """Demo reset. Put the engine-room model back to steady normal running and the detectors back to what
        they knew just before the simulated fault was started (see ``_keep_before_fault``), with the short memory
        (load lags, CUSUM sums, trend windows) started afresh. Neither the reset nor what a model half-learned
        from the fault is then taken for a new fault. Alarm limits and the levels fixed while commissioning are
        kept. Reading events that are open are closed here: left open, they would swallow the first warnings of a
        scenario that is started again within the usual clearing time. A sensor that has stopped sending is not
        touched; that fault closes when the sensor is heard again."""
        if self.sim is None:
            return
        with self._lock:
            for name, load in (getattr(self, "_before_fault_loads", None) or {}).items():
                if name in self.sim.engines:
                    self.sim.engines[name].load_set = load
            self._before_fault_loads = None
            self.sim.restore_normal()
            loads: list[float] = []
            for eng, lag in self.lags.items():
                ls = self.load_sensor.get(eng)
                if eng == "_room" or ls is None:
                    continue
                load = self.sim.truth(ls)
                loads.append(load)
                lag.settle(load)
            if loads:
                self.lags["_room"].settle(sum(loads) / len(loads))
            for sid, m in self.monitors.items():
                m.restore((self._before_fault or {}).get(sid))
            self._before_fault, self._fault_free_s = None, 0.0
            self.joint_run.clear()
            self.paused = False
            now = self.clock.now()
            for t in self.tracks.values():
                if t.hazard == "sensor_fault":
                    continue
                if t.open_id:
                    self._close(t, now, "demo reset")
                t.run, t.statements, t.inside_since = 0, [], None

    def start(self) -> None:
        if self.sim is None or self._thread is not None:
            return
        period = 1.0 / float(self.policy.get("rate_hz", 1.0))

        def run() -> None:
            while not self._stop.is_set():
                t0 = self.clock.perf()
                try:
                    self.step(period)
                    self.tick()
                except Exception:  # keep the gateway alive
                    log.exception("telemetry step failed")
                self._stop.wait(max(0.0, period - (self.clock.perf() - t0)))

        self._thread = threading.Thread(target=run, name="telemetry", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {"ok": self.telemetry_ok(), "paused": self.paused, "commissioned": self.commissioned, "counts": dict(self.counts),
                    "sensors": [{**self.sensors[sid], **self.latest.get(sid, {}),
                                 **({"detector": self.monitors[sid].info()} if sid in self.monitors else {})}
                                for sid in self.sensors],
                    "open": [{"event_id": t.open_id, "hazard": t.hazard, "sensor_id": t.sensor_id, "start_ts": t.start_ts}
                             for t in self.tracks.values() if t.open_id],
                    "sim": self.sim.state() if self.sim is not None else None}

    def series(self, sensor_id: str, seconds: float = 600.0) -> list[tuple[float, float, float | None]]:
        with self._lock:
            h = list(self.history.get(sensor_id, ()))
        if not h:
            return []
        cut = h[-1][0] - seconds
        return [p for p in h if p[0] >= cut]
