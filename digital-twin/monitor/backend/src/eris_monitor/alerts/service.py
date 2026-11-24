"""Alert service: the alarm path.

Order of work when an event is confirmed, and it never changes:

1. Build the alert with template text. No model is asked.
2. Save it (alert row and event row in one transaction).
3. Publish it to the console.

If step 2 fails the alert is still published, marked ``storage_ok: false``, and the write
is retried until it succeeds. The explanation from a language model and the evidence clip
arrive later as updates to an alert that already exists. An alert therefore reaches the
crew whether or not the cloud, the local model or the disk are working.

Every alert records where it came from (``source``: a live sensor, a recording, or a simulation) at the moment
it is raised. For the control-room screen the open alerts are grouped by space into incidents
(:meth:`AlertService.incidents`): one place on the boat, one block on the screen, with every camera and sensor
that agrees listed as a signal. Camera and sensor faults are kept apart from hazards.
"""
from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from typing import Any, Callable

from sqlalchemy import func, select

from ..db import Database, StorageError
from ..db.models import AlertRow, Audit, EventRow
from ..db.retry import RetryQueue
from ..schemas import (T_ALERT_NEW, T_ALERT_UPDATED, T_EVENT_CLOSED, T_EVENT_CONFIRMED, T_EVENT_SUSTAINED, T_EVIDENCE,
                       T_EXPLANATION, Alert)
from ..util import new_id, r3
from .notify import Notifier
from .policy import HAZARD_NAMES, ORDER, render_template, severity_for

log = logging.getLogger("eris_monitor.alerts")
SOURCE_RANK = {"template": 0, "local model": 1, "cloud": 2}
TRANSITIONS = {("active", "acknowledged"), ("active", "resolved"), ("acknowledged", "resolved")}
# Not hazards: the system cannot see or cannot be trusted somewhere. Shown as faults, never as an incident.
FAULT_HAZARDS = ("camera_loss", "camera_frozen", "camera_dark", "sensor_fault", "security")
LEVEL_OF = {"critical": "ALARM", "high": "ALARM", "medium": "WARNING", "low": "CAUTION"}
LEVEL_RANK = {"ALARM": 3, "WARNING": 2, "CAUTION": 1}
# At equal level the incident is named after the first of these that a member reports.
LEAD_ORDER = ("fire", "smoke", "leak", "overheating", "low_oil_pressure", "abnormal_motion", "telemetry_anomaly")
UNKNOWN_SOURCE = {"kind": "live", "title": None}   # nothing says otherwise: treat it as real
CAMERA_FINDINGS = {"fire": "sees flame", "smoke": "sees smoke", "leak": "sees liquid on the floor",
                   "overheating": "sees a hot spot", "abnormal_motion": "sees something moving"}
# The same findings once the camera no longer reports them (the alarm can still be open).
CAMERA_FINDINGS_PAST = {"fire": "saw flame", "smoke": "saw smoke", "leak": "saw liquid on the floor",
                        "overheating": "saw a hot spot", "abnormal_motion": "saw something moving"}
# (headline when a camera reports it, headline when a sensor reports it); {space} is "the engine room".
HEADLINES = {"fire": ("Fire in {space}", "Fire in {space}"),
             "smoke": ("Smoke in {space}", "Smoke in {space}"),
             "leak": ("Liquid on the floor in {space}", "High bilge level in {space}"),
             "overheating": ("Hot spot in {space}", "Overheating in {space}"),
             "low_oil_pressure": ("Low oil pressure in {space}", "Low oil pressure in {space}"),
             "abnormal_motion": ("Unusual movement in {space}", "High vibration in {space}"),
             "telemetry_anomaly": ("Unusual reading in {space}", "Unusual reading in {space}")}
FAULT_TEXT = {"camera_loss": "{device} has no picture.", "camera_frozen": "{device} picture is frozen.",
              "camera_dark": "{device} picture is too dark.",
              "sensor_fault": "{device} is not giving a usable reading.",
              "security": "A request for {space} failed its evidence check. Nothing was done because of it."}
# A fault that has cleared by itself but is still on the list: said in the past tense.
FAULT_TEXT_CLEARED = {"camera_loss": "{device} had no picture.", "camera_frozen": "{device} picture was frozen.",
                      "camera_dark": "{device} picture was too dark.",
                      "sensor_fault": "{device} was not giving a usable reading."}
ONE_OFF_HAZARDS = ("security",)      # an occurrence, not a condition: there is nothing that is "still detected"
STILL_DETECTED = "It is still being detected. Give a reason to close it anyway."


class AlertError(RuntimeError):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def alert_dict(r: AlertRow, legacy_source: Callable[[str | None, str | None], dict] | None = None) -> dict[str, Any]:
    """An alert as the API returns it. ``source`` says whether it came from a live sensor, a recording or a
    simulation; rows written before that was recorded get ``legacy_source`` (kind only, no title)."""
    source = (r.meta or {}).get("source") or (legacy_source(r.camera, r.sensor_id) if legacy_source else dict(UNKNOWN_SOURCE))
    return {"id": r.id, "type": "alert", "event_id": r.event_id, "hazard": r.hazard, "severity": r.severity,
            "status": r.status, "space": r.space, "camera": r.camera, "sensor_id": r.sensor_id, "origin": r.origin,
            "title": r.title, "explanation": r.explanation, "explanation_source": r.explanation_source,
            "explanation_model": r.explanation_model, "recommended_actions": r.recommended_actions or [],
            "citations": r.citations or [], "peak_confidence": r.peak_confidence, "start_ts": r.start_ts,
            "created_ts": r.created_ts, "updated_ts": r.updated_ts, "ack_ts": r.ack_ts, "ack_by": r.ack_by,
            "resolved_ts": r.resolved_ts, "resolved_by": r.resolved_by, "disposition": r.disposition, "note": r.note,
            "evidence": r.evidence or {}, "recurrences": r.recurrences, "meta": r.meta or {}, "storage_ok": True,
            "source": {"kind": source.get("kind", "live"), "title": source.get("title")}}


class AlertService:
    name = "alerts"

    def __init__(self, bus, db: Database, clock, policy: dict[str, Any], vessel=None, registry=None,
                 source_of: Callable[..., dict] | None = None, limits: dict[str, Any] | None = None,
                 other_faults: Callable[[], list[dict]] | None = None) -> None:
        """``source_of(camera, sensor_id, legacy=False)`` says what a camera or sensor is showing: a live feed, a
        recording or a simulation. ``limits`` are the telemetry alarm limits by quantity (for "reads above its
        alarm limit"). ``other_faults()`` lists faults that are not alerts (the telemetry gateway being silent)."""
        self.bus, self.db, self.clock, self.policy = bus, db, clock, policy
        self.vessel, self.registry = vessel, registry
        self.source_of, self.limits, self.other_faults = source_of, limits or {}, other_faults
        self._startup_close_pending = False
        self.retry = RetryQueue("alerts")
        self._lock = threading.RLock()
        self.unsaved: OrderedDict[str, dict[str, Any]] = OrderedDict()  # raised but not yet on disk
        self.by_event: dict[str, str] = {}
        self._peak_written: dict[str, float] = {}
        self.raised = 0
        self._escalated: dict[str, int] = {}
        self._last_escalation_check = 0.0
        self._escalation_started = False
        self.notifier = Notifier()

    def start(self) -> None:
        self.bus.subscribe(T_EVENT_CONFIRMED, self._on_event, "alerts.events")
        self.bus.subscribe(T_EVENT_SUSTAINED, self._on_sustained, "alerts.sustained")
        self.bus.subscribe(T_EVENT_CLOSED, self._on_closed, "alerts.closed")
        self.bus.subscribe(T_EXPLANATION, self._on_explanation, "alerts.explanations")
        self.bus.subscribe(T_EVIDENCE, self._on_evidence, "alerts.evidence")

    # ---- names -------------------------------------------------------------------
    def _names(self, space: str, sensor_id: str | None) -> tuple[str, str]:
        space_name = self.vessel.space_name(space) if self.vessel else space.replace("_", " ")
        sensor_name = sensor_id or "the system"
        if self.registry and sensor_id:
            info = self.registry.snapshot().get(sensor_id)
            if info:
                sensor_name = info["name"]
        return space_name[:1].lower() + space_name[1:], sensor_name

    # ---- provenance ----------------------------------------------------------------
    def _source(self, camera: str | None, sensor_id: str | None, legacy: bool = False) -> dict[str, Any]:
        if self.source_of is None:
            return dict(UNKNOWN_SOURCE)
        try:
            src = self.source_of(camera, sensor_id, legacy=legacy) or UNKNOWN_SOURCE
        except Exception:  # noqa: BLE001 - a label must never stop an alarm
            log.exception("could not tell the source of %s", camera or sensor_id)
            src = UNKNOWN_SOURCE
        return {"kind": src.get("kind", "live"), "title": src.get("title")}

    def _legacy_source(self, camera: str | None, sensor_id: str | None) -> dict[str, Any]:
        return self._source(camera, sensor_id, legacy=True)

    def _dict(self, row: AlertRow) -> dict[str, Any]:
        return alert_dict(row, self._legacy_source)

    # ---- the alarm path ------------------------------------------------------------

    def open_alerts(self) -> list[dict[str, Any]]:
        """Every alert that is not resolved, oldest first, including those raised but not yet saved."""
        try:
            with self.db.read() as s:
                rows = [self._dict(r) for r in s.scalars(select(AlertRow).where(AlertRow.status != "resolved")
                                                         .order_by(AlertRow.created_ts))]
        except Exception:  # noqa: BLE001 - an alarm that is not on disk yet must still be shown
            log.exception("could not read open alerts from storage")
            rows = []
        with self._lock:
            pending = [dict(a, storage_ok=False) for a in self.unsaved.values() if a.get("status") != "resolved"]
        have = {r["id"] for r in rows}
        out = sorted(rows + [p for p in pending if p["id"] not in have], key=lambda a: a["created_ts"])
        self._event_ends(out)
        return out

    def _event_ends(self, alerts: list[dict[str, Any]]) -> None:
        """Set ``event_end_ts`` on each alert: None while the camera or sensor still reports it, else the time
        its last event ended. An alert that was re-armed has several events (the most recent twenty are
        looked at). An event that cannot be read counts as still running: never say "gone" on a guess."""
        with self._lock:
            mine: dict[str, list[str]] = {}
            for event_id, alert_id in self.by_event.items():
                mine.setdefault(alert_id, []).append(event_id)
        wanted = {a["id"]: list(dict.fromkeys([a["event_id"]] + mine.get(a["id"], [])[-20:])) for a in alerts}
        ids = sorted({e for events in wanted.values() for e in events})
        ends: dict[str, float | None] = {}
        try:
            with self.db.read() as s:
                for i in range(0, len(ids), 400):
                    ends.update({eid: end for eid, end in
                                 s.execute(select(EventRow.id, EventRow.end_ts).where(EventRow.id.in_(ids[i:i + 400])))})
        except Exception:  # noqa: BLE001 - storage away: everything counts as still running
            log.exception("could not read event ends from storage")
            ends = {}
        for a in alerts:
            known = [ends[e] for e in wanted[a["id"]] if e in ends]
            still = not known or len(known) < len(wanted[a["id"]]) or any(end is None for end in known)
            a["event_end_ts"] = None if still else max(known)

    def _device(self, a: dict[str, Any]) -> tuple[str, str, str]:
        """(device id, plain short name, kind) of the camera or sensor behind an alert."""
        if a.get("camera"):
            spec = self.vessel.camera(a["camera"]) if self.vessel else None
            kind, did = "camera", a["camera"]
        elif a.get("origin") == "telemetry" and a.get("sensor_id"):
            spec = self.vessel.sensor(a["sensor_id"]) if self.vessel else None
            kind, did = "sensor", a["sensor_id"]
        else:
            return a.get("sensor_id") or "system", "The system", "system"
        name = (spec or {}).get("short_name") or (spec or {}).get("name")
        if not name and self.registry:
            name = (self.registry.snapshot().get(did) or {}).get("name")
        name = name or did
        return did, name[:1].upper() + name[1:], kind

    def _finding(self, a: dict[str, Any], kind: str, past: bool = False) -> str:
        hazard = a["hazard"]
        if kind == "camera":
            if past:
                return CAMERA_FINDINGS_PAST.get(hazard, "saw " + HAZARD_NAMES.get(hazard, hazard.replace("_", " ")))
            return CAMERA_FINDINGS.get(hazard, "sees " + HAZARD_NAMES.get(hazard, hazard.replace("_", " ")))
        if kind == "sensor":
            if hazard == "telemetry_anomaly":
                return "gave an unusual reading" if past else "unusual reading"
            spec = (self.vessel.sensor(a["sensor_id"]) if self.vessel else None) or \
                (self.registry.snapshot().get(a["sensor_id"]) if self.registry else None) or {}
            lim = self.limits.get(spec.get("quantity") or "") or {}
            above = spec.get("warn_above", lim.get("above")) is not None
            below = spec.get("warn_below", lim.get("below")) is not None
            side = "above" if above and not below else "below" if below and not above else "past"
            return f"{'read' if past else 'reads'} {side} its alarm limit"
        return ("reported " if past else "reports ") + HAZARD_NAMES.get(hazard, hazard.replace("_", " "))

    def _steps(self, a: dict[str, Any]) -> list[str]:
        """What to do, from the alarm policy template for this hazard. Never from a language model."""
        templates = self.policy.get("templates") or {}
        key = f"telemetry:{a['hazard']}" if a.get("origin") == "telemetry" and f"telemetry:{a['hazard']}" in templates else a["hazard"]
        t = templates.get(key) or templates.get("default") or {}
        return [str(x) for x in (t.get("actions") or [])]

    def _operator_names(self) -> dict[str, str]:
        if not self.registry:
            return {}
        try:
            return {o["id"]: o["name"] for o in self.registry.operator_list()}
        except Exception:  # noqa: BLE001
            return {}

    def _incident(self, space: str, members: list[dict[str, Any]], names: dict[str, str]) -> dict[str, Any]:
        def rank(a: dict[str, Any]) -> tuple:
            # Display level first ("high" and "critical" are both ALARM), then the hazard order, then the finer
            # severity: a critical smoke alert must not take the name of the incident from a high fire alert.
            lead = LEAD_ORDER.index(a["hazard"]) if a["hazard"] in LEAD_ORDER else len(LEAD_ORDER)
            return (-LEVEL_RANK[LEVEL_OF.get(a["severity"], "CAUTION")], lead,
                    -(ORDER.index(a["severity"]) if a["severity"] in ORDER else 0), a["start_ts"])

        members = sorted(members, key=rank)
        lead = members[0]
        level = LEVEL_OF.get(lead["severity"], "CAUTION")
        space_name = self.vessel.space_name(space) if self.vessel else space.replace("_", " ")
        the_space = "the " + space_name[:1].lower() + space_name[1:]
        _, _, lead_kind = self._device(lead)
        pair = HEADLINES.get(lead["hazard"])
        if pair:
            headline = pair[1 if lead_kind == "sensor" else 0].format(space=the_space)
        else:
            what = HAZARD_NAMES.get(lead["hazard"], lead["hazard"].replace("_", " "))
            headline = f"{what[:1].upper() + what[1:]} in {the_space}"
        acknowledged = all(m["status"] == "acknowledged" for m in members)
        last_ack = max((m for m in members if m.get("ack_ts")), key=lambda m: m["ack_ts"], default=None) if acknowledged else None
        signals, seen = [], set()
        for m in members:            # most severe first, so a device keeps its most serious finding
            did, dname, kind = self._device(m)
            if did in seen:
                continue
            seen.add(did)
            ended = m.get("event_end_ts")
            signals.append({"device_id": did, "device_name": dname, "kind": kind, "finding": self._finding(m, kind),
                            "finding_past": self._finding(m, kind, past=True),
                            "alert_id": m["id"], "level": LEVEL_OF.get(m["severity"], "CAUTION"),
                            "present": ended is None, "cleared_ts": ended})
        present = any(m.get("event_end_ts") is None for m in members)
        with_picture = [m for m in [lead] + sorted(members, key=lambda a: a["start_ts"])
                        if m.get("camera") and ((m.get("evidence") or {}).get("snapshot") or {}).get("file")]
        ev = (with_picture[0].get("evidence") or {}) if with_picture else {}
        snapshot, clip = (ev.get("snapshot") or {}).get("file"), (ev.get("clip") or {}).get("file")
        steps = self._steps(lead)
        return {"space": space, "space_name": space_name, "level": level, "hazard": lead["hazard"], "headline": headline,
                "do_this_now": steps[0] if steps else "Look at the camera for this space, then go and check if it is safe.",
                "steps": steps, "started_ts": min(m["start_ts"] for m in members), "acknowledged": acknowledged,
                "ack_by": last_ack["ack_by"] if last_ack else None,
                "ack_by_name": names.get(last_ack["ack_by"], last_ack["ack_by"]) if last_ack else None,
                "ack_ts": last_ack["ack_ts"] if last_ack else None, "source": dict(lead["source"]),
                "present": present, "cleared_ts": None if present else max(m["event_end_ts"] for m in members),
                "lead_alert_id": lead["id"], "alert_ids": [m["id"] for m in members], "signals": signals,
                "evidence": {"snapshot_url": f"/api/evidence/{snapshot}" if snapshot else None,
                             "clip_url": f"/api/evidence/{clip}" if clip else None,
                             "alert_id": with_picture[0]["id"] if with_picture else None}}


    def _fault(self, a: dict[str, Any]) -> dict[str, Any]:
        did, dname, kind = self._device(a)
        space_name = self.vessel.space_name(a["space"]) if self.vessel else a["space"].replace("_", " ")
        cleared = None if a["hazard"] in ONE_OFF_HAZARDS else a.get("event_end_ts")
        texts = FAULT_TEXT_CLEARED if cleared is not None and a["hazard"] in FAULT_TEXT_CLEARED else FAULT_TEXT
        text = texts.get(a["hazard"], "{device}: " + a["title"]).format(
            device=dname, space="the " + space_name[:1].lower() + space_name[1:])
        return {"alert_id": a["id"], "text": text, "since_ts": a["start_ts"], "acknowledged": a["status"] == "acknowledged",
                "cleared_ts": cleared, "one_off": a["hazard"] in ONE_OFF_HAZARDS,
                "hazard": a["hazard"], "device_id": did, "kind": kind, "space": a["space"], "source": dict(a["source"])}

    def incidents(self) -> dict[str, Any]:
        """The state of the boat for the control-room screen: open alerts grouped by space.

        One incident per space. Its level is that of its most severe member and it is named after that member
        (fire before smoke before the rest at equal level). Every camera or sensor that reports something there
        is one ``signal``; ``present`` says whether it still reports it now. Camera and sensor faults are listed
        apart as ``faults``; one that has cleared carries ``cleared_ts``. Order: unacknowledged first, then the
        highest level, then the newest."""
        names = self._operator_names()
        groups: dict[str, list[dict[str, Any]]] = {}
        faults: list[dict[str, Any]] = []
        for a in self.open_alerts():
            if a["hazard"] in FAULT_HAZARDS:
                faults.append(self._fault(a))
            else:
                groups.setdefault(a["space"], []).append(a)
        incidents = [self._incident(space, members, names) for space, members in groups.items()]
        incidents.sort(key=lambda i: (i["acknowledged"], -LEVEL_RANK[i["level"]], -i["started_ts"]))
        if self.other_faults is not None:
            try:
                faults += list(self.other_faults())
            except Exception:  # noqa: BLE001
                log.exception("could not list system faults")
        faults.sort(key=lambda f: (f["acknowledged"], -(f.get("since_ts") or 0.0)))
        top = max((i["level"] for i in incidents), key=LEVEL_RANK.get, default=None)
        return {"ts": r3(self.clock.now()), "state": top.lower() if top else "normal", "incidents": incidents, "faults": faults}

    def incident(self, space: str) -> dict[str, Any] | None:
        return next((i for i in self.incidents()["incidents"] if i["space"] == space), None)

