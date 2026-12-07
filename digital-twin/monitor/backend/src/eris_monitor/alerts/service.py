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
    def _on_event(self, topic: str, ev: dict[str, Any]) -> None:
        now = self.clock.now()
        event_row = dict(id=ev["id"], hazard=ev["hazard"], space=ev["space"], camera=ev.get("camera"),
                         sensor_id=ev["sensor_id"], origin=ev.get("origin", "vision"), start_ts=ev["start_ts"],
                         end_ts=ev.get("end_ts"), peak_confidence=ev["peak_confidence"],
                         state="closed" if ev.get("end_ts") else "open", mode=ev.get("mode", "hysteresis"),
                         meta={"detectors": ev.get("detectors") or [], "statement_ids": ev.get("statement_ids") or [],
                               "within_cooldown_of": ev.get("within_cooldown_of"), "confirmed_ts": ev["ts"],
                               "security": ev.get("security")})
        prior = ev.get("within_cooldown_of")
        with self._lock:
            prior_alert = self.by_event.get(prior) if prior else None
        if prior and prior_alert is None:
            with self.db.read() as s:
                prior_alert = s.scalar(select(AlertRow.id).where(AlertRow.event_id == prior))
        if prior_alert is None:
            # Alarm flood control (ISA-18.2 "chattering"): while an alert for the same hazard from the same camera or
            # sensor in the same space is still open, a new event re-arms it as a recurrence instead of opening another.
            try:
                with self.db.read() as s:
                    prior_alert = s.scalar(select(AlertRow.id).where(
                        AlertRow.hazard == ev["hazard"], AlertRow.space == ev["space"],
                        AlertRow.camera == ev.get("camera"), AlertRow.sensor_id == ev["sensor_id"],
                        AlertRow.status != "resolved").order_by(AlertRow.created_ts.desc()).limit(1))
            except StorageError:
                prior_alert = None
        if prior_alert:
            # Never fold a new event into an alert that is already closed: a real fire just after a "false alarm"
            # must raise a new, visible alert (found in the audit).
            try:
                with self.db.read() as s:
                    st = s.scalar(select(AlertRow.status).where(AlertRow.id == prior_alert))
            except StorageError:
                st = None
            if st == "resolved":
                prior_alert = None
        if prior_alert:
            self.by_event[ev["id"]] = prior_alert

            def write_recurrence() -> None:
                with self.db.write() as s:
                    if s.get(EventRow, ev["id"]) is None:
                        s.add(EventRow(**event_row))
                    row = s.get(AlertRow, prior_alert)
                    if row is not None:
                        row.recurrences += 1
                        row.peak_confidence = max(row.peak_confidence, ev["peak_confidence"])
                        row.updated_ts = now

            self.retry.run(f"recurrence of {prior_alert}", write_recurrence)
            self._publish_update(prior_alert, {"recurrence_event": ev["id"]})
            return

        space_name, sensor_name = self._names(ev["space"], ev.get("camera") or ev.get("sensor_id"))
        # A telemetry event has its own wording and severity ("coolant above its limit" is not "hot spot in view").
        key = ev["hazard"]
        if ev.get("origin") == "telemetry" and f"telemetry:{key}" in (self.policy.get("templates") or {}):
            key = f"telemetry:{key}"
        severity = severity_for(key, ev["peak_confidence"], self.policy)
        text = render_template(key, self.policy, space_name=space_name, sensor_name=sensor_name,
                               start_ts=ev["start_ts"], confidence=ev["peak_confidence"],
                               confirm_s=f"{max(0.0, ev['ts'] - ev['start_ts']):.1f}", detail=ev.get("note") or "")
        alert = Alert(id=new_id("alr"), source="alerts", ts=r3(now), event_id=ev["id"], hazard=ev["hazard"],
                      severity=severity, space=ev["space"], camera=ev.get("camera"), sensor_id=ev.get("sensor_id"),
                      origin=ev.get("origin", "vision"), title=text["title"], explanation=text["explanation"],
                      explanation_source="template", recommended_actions=text["actions"],
                      peak_confidence=ev["peak_confidence"], start_ts=ev["start_ts"]).model_dump()
        # What the camera or sensor was showing when this was raised: live, a recording, or a simulation. Stored
        # with the alert, so a replayed ship fire can never later be read as this boat.
        source = self._source(ev.get("camera"), ev.get("sensor_id"))
        meta = {"confirmed_ts": ev["ts"], "first_frame_ts": ev.get("first_frame_ts"), "detectors": ev.get("detectors") or [],
                "mode": ev.get("mode"), "peak_statement_id": ev.get("peak_statement_id"), "security": ev.get("security"),
                "source": source}
        alert.update(created_ts=r3(now), updated_ts=r3(now), ack_ts=None, ack_by=None, resolved_ts=None, resolved_by=None,
                     disposition=None, note=None, evidence={}, citations=[], explanation_model=None, meta=meta,
                     source=dict(source))

        def write() -> None:
            with self.db.write() as s:
                if s.get(EventRow, ev["id"]) is None:
                    s.add(EventRow(**event_row))
                if s.scalar(select(AlertRow.id).where(AlertRow.event_id == ev["id"])) is None:
                    s.add(AlertRow(
                        id=alert["id"], event_id=ev["id"], hazard=alert["hazard"], severity=alert["severity"],
                        status=alert["status"], space=alert["space"], camera=alert["camera"], sensor_id=alert["sensor_id"],
                        origin=alert["origin"], title=alert["title"], explanation=alert["explanation"],
                        explanation_source="template", recommended_actions=alert["recommended_actions"], citations=[],
                        peak_confidence=alert["peak_confidence"], start_ts=alert["start_ts"], created_ts=now,
                        updated_ts=now, evidence={}, recurrences=0, meta=meta))
            with self._lock:
                self.unsaved.pop(alert["id"], None)

        with self._lock:
            self.by_event[ev["id"]] = alert["id"]
            self.unsaved[alert["id"]] = alert
        alert["storage_ok"] = self.retry.run(f"alert {alert['id']}", write)
        self.raised += 1
        alert["meta"]["raised_ts"] = r3(self.clock.now())
        self.bus.publish(T_ALERT_NEW, alert)
        log.info("ALERT %s %s in %s (%s, conf %.2f)%s", alert["severity"].upper(), alert["hazard"], alert["space"],
                 alert["id"], alert["peak_confidence"], "" if alert["storage_ok"] else " [not yet stored]")

    def _on_sustained(self, topic: str, msg: dict[str, Any]) -> None:
        alert_id = self.by_event.get(msg["event_id"])
        peak = float(msg.get("peak_confidence") or 0.0)
        if not alert_id or peak <= self._peak_written.get(alert_id, 0.0) + 0.01:
            return
        self._peak_written[alert_id] = peak
        changed: dict[str, Any] = {}

        def write() -> None:
            with self.db.write() as s:
                ev = s.get(EventRow, msg["event_id"])
                if ev is not None and peak > ev.peak_confidence:
                    ev.peak_confidence = peak
                row = s.get(AlertRow, alert_id)
                if row is not None and peak > row.peak_confidence:
                    row.peak_confidence = peak
                    sev = severity_for(row.hazard, peak, self.policy)
                    if ORDER.index(sev) > ORDER.index(row.severity):
                        row.severity = sev
                        changed["severity"] = sev
                    row.updated_ts = self.clock.now()

        self.retry.run(f"peak of {alert_id}", write)
        if changed:
            self._publish_update(alert_id, changed)

    def _on_closed(self, topic: str, msg: dict[str, Any]) -> None:
        def write() -> None:
            with self.db.write() as s:
                ev = s.get(EventRow, msg["event_id"])
                if ev is not None:
                    ev.end_ts, ev.state = msg["end_ts"], "closed"
                    ev.peak_confidence = max(ev.peak_confidence, float(msg.get("peak_confidence") or 0.0))

        self.retry.run(f"close of {msg['event_id']}", write)
        alert_id = self.by_event.get(msg["event_id"])
        if alert_id:
            self._publish_update(alert_id, {"event_end_ts": msg["end_ts"]})
            self._close_cleared_fault(alert_id, msg.get("note"))

    def _close_cleared_fault(self, alert_id: str, note: str | None) -> None:
        """A camera or sensor fault that has cleared and that somebody has acknowledged needs nobody any more:
        close it. One that nobody has acknowledged stays on the list, in the past tense, until a person closes
        it, so that a camera that was blind for a while is not forgotten without anyone having seen it."""
        try:
            current = self.get(alert_id)
            if current is None or current["hazard"] not in FAULT_HAZARDS or current["status"] != "acknowledged":
                return
            self._event_ends([current])
            if current["event_end_ts"] is None:
                return
            self._transition(alert_id, "resolved", "system:cleared", disposition="confirmed", note=note)
        except AlertError:
            pass        # closed by a person a moment ago, or storage is away: it stays listed as cleared
        except Exception:  # noqa: BLE001 - tidying up must never break the alarm path
            log.exception("could not close the cleared fault %s", alert_id)

    def _on_explanation(self, topic: str, msg: dict[str, Any]) -> None:
        alert_id = msg["alert_id"]
        applied: dict[str, Any] = {}

        def write() -> None:
            with self.db.write() as s:
                row = s.get(AlertRow, alert_id)
                if row is None or SOURCE_RANK.get(msg["explanation_source"], 0) < SOURCE_RANK.get(row.explanation_source, 0):
                    return
                row.explanation, row.explanation_source = msg["text"], msg["explanation_source"]
                row.explanation_model = msg.get("model")
                if msg.get("recommended_actions"):
                    row.recommended_actions = msg["recommended_actions"]
                row.citations = msg.get("citations") or []
                row.updated_ts = self.clock.now()
                applied["ok"] = True

        self.retry.run(f"explanation of {alert_id}", write)
        if applied:
            self._publish_update(alert_id, {"explanation_source": msg["explanation_source"]})

    def _on_evidence(self, topic: str, msg: dict[str, Any]) -> None:
        alert_id = msg.get("alert_id") or self.by_event.get(msg.get("event_id", ""))
        if not alert_id:
            return

        def write() -> None:
            with self.db.write() as s:
                row = s.get(AlertRow, alert_id)
                if row is not None:
                    row.evidence = {**(row.evidence or {}), **msg["evidence"]}
                    row.updated_ts = self.clock.now()

        self.retry.run(f"evidence of {alert_id}", write)
        self._publish_update(alert_id, {"evidence": list(msg["evidence"])})

    def _publish_update(self, alert_id: str, change: dict[str, Any]) -> None:
        current = self.get(alert_id)
        if current is not None:
            self.bus.publish(T_ALERT_UPDATED, {**current, "change": change})

    def tick(self) -> int:
        self._escalate()
        return self.retry.flush()

    def _escalate(self) -> None:
        """Re-announce ALARM-priority alerts nobody has acknowledged: after `escalate_after_s`, then every
        `escalate_every_s`. Each escalation is published (the console re-alarms) and pushed off-console if configured."""
        now = self.clock.now()
        if now - self._last_escalation_check < 5:
            return
        if self._startup_close_pending:
            return      # alerts left over from an earlier run are still being closed: do not announce them
        self._last_escalation_check = now
        esc = self.policy.get("escalation") or {}
        first, every = float(esc.get("after_s", 120)), float(esc.get("every_s", 300))
        try:
            with self.db.read() as s:
                rows = list(s.execute(select(AlertRow.id, AlertRow.title, AlertRow.space, AlertRow.severity, AlertRow.created_ts)
                                      .where(AlertRow.status == "active", AlertRow.severity.in_(("critical", "high")))))
        except StorageError:
            return
        due_now = []
        for aid, title, space, sev, created in rows:
            age = now - created
            if age < first:
                continue
            target = 1 + int((age - first) // every)       # the level this alert should be at now
            if target > self._escalated.get(aid, 0):
                self._escalated[aid] = target            # jump straight there: one announcement, never a catch-up burst
                due_now.append((aid, title, space, sev, age, target))
        if not due_now:
            return
        if not self._escalation_started:
            # First pass after a (re)start: one combined reminder instead of one per old alarm. In demo mode nothing
            # is left to remind about (close_open ran at start-up); with live sources the alarms that were kept are.
            self._escalation_started = True
            if len(due_now) > 1:
                titles = sorted({t for _, t, *_ in due_now})
                msg = {"alert_id": None, "level": 0, "count": len(due_now), "unacknowledged_s": round(max(x[4] for x in due_now)),
                       "title": f"{len(due_now)} alarms still unacknowledged after restart: " + "; ".join(titles[:3]), "space": None}
                self.bus.publish("alerts/escalated", msg)
                self.notifier.send("ALARMS not acknowledged", msg["title"], "high")
                log.warning("ESCALATION after restart: %d unacknowledged alarms", len(due_now))
                return
        self._escalation_started = True
        for aid, title, space, sev, age, level in due_now:
            msg = {"alert_id": aid, "level": level, "unacknowledged_s": round(age), "title": title, "space": space}
            self.bus.publish("alerts/escalated", msg)
            space_name = self.vessel.space_name(space) if self.vessel else space
            self.notifier.send(f"ALARM not acknowledged: {title}", f"{space_name}. Unacknowledged for {int(age // 60)} min.",
                               "urgent" if sev == "critical" else "high")
            log.warning("ESCALATION %d: %s unacknowledged for %.0f s", level, aid, age)

    # ---- lifecycle -----------------------------------------------------------------
    def _transition(self, alert_id: str, to: str, operator: str, disposition: str | None = None,
                    note: str | None = None) -> dict[str, Any]:
        now = self.clock.now()
        try:
            with self.db.write() as s:
                row = s.get(AlertRow, alert_id)
                if row is None:
                    raise AlertError("Alert not found", 404)
                if (row.status, to) not in TRANSITIONS:
                    raise AlertError(f"An alert that is {row.status} cannot be {to}.", 409)
                row.status, row.updated_ts = to, now
                if to == "acknowledged":
                    row.ack_ts, row.ack_by = now, operator
                else:
                    row.resolved_ts, row.resolved_by = now, operator
                    row.disposition = disposition or "confirmed"
                if note:
                    row.note = note
                s.add(Audit(ts=now, actor=operator, verb=to, target=alert_id, detail={"disposition": disposition, "note": note}))
                out = self._dict(row)
        except StorageError as exc:
            raise AlertError(f"Storage is not available: {exc}", 503) from exc
        self.bus.publish(T_ALERT_UPDATED, {**out, "change": {"status": to}})
        return out

    def acknowledge(self, alert_id: str, operator: str, note: str | None = None) -> dict[str, Any]:
        return self._transition(alert_id, "acknowledged", operator, note=note)

    def resolve(self, alert_id: str, operator: str, disposition: str | None = None, note: str | None = None) -> dict[str, Any]:
        """Close an alert. While the camera or sensor still reports the hazard this needs a reason (``note``):
        an event that is still running raises nothing new, so closing it would leave the screen NORMAL with
        the hazard still there."""
        if disposition not in (None, "confirmed", "false_alarm", "test"):
            raise AlertError("disposition must be confirmed, false_alarm or test", 422)
        note = (note or "").strip() or None
        if note is None:
            current = self.get(alert_id)
            if current is not None and current["status"] != "resolved" and current["hazard"] not in ONE_OFF_HAZARDS:
                self._event_ends([current])
                if current["event_end_ts"] is None:
                    raise AlertError(STILL_DETECTED, 409)
        return self._transition(alert_id, "resolved", operator, disposition=disposition, note=note)

    def close_open(self, actor: str, note: str, keep_live: bool = False) -> list[str]:
        """Close every open alert as a test: ``resolved``, disposition ``test``, by ``actor``.

        Used at start-up (``system:restart``: alarms left open by an earlier run, so the screen starts NORMAL) and
        by the demo "reset" scenario (``system:reset``). With ``keep_live`` an alert whose source was a live
        camera or sensor is left alone: only what came from a recording, a drawn scene or the engine model is
        closed. This vessel is entirely demo, so the runtime passes ``keep_live=False`` while ``demo_mode`` is on.
        A fire that is really still burning is detected again within seconds and raises a new alert.
        Returns the ids closed now (none if storage failed: the close is then retried with the other writes)."""
        now = self.clock.now()
        closed: list[dict[str, Any]] = []

        def write() -> None:
            closed.clear()
            with self.db.write() as s:
                rows = s.scalars(select(AlertRow).where(AlertRow.status != "resolved", AlertRow.created_ts <= now))
                for row in rows:
                    source = (row.meta or {}).get("source") or self._legacy_source(row.camera, row.sensor_id)
                    if keep_live and source.get("kind") == "live":
                        continue
                    row.status, row.updated_ts = "resolved", now
                    row.resolved_ts, row.resolved_by, row.disposition = now, actor, "test"
                    row.note = note if not row.note else f"{row.note} | {note}"
                    s.add(Audit(ts=now, actor=actor, verb="resolved", target=row.id, detail={"disposition": "test", "note": note}))
                    closed.append(self._dict(row))
            if actor == "system:restart":
                self._startup_close_pending = False
            for out in closed:
                self.bus.publish(T_ALERT_UPDATED, {**out, "change": {"status": "resolved"}})
            if closed:
                log.info("%d open alert(s) closed as test by %s", len(closed), actor)

        if actor == "system:restart":
            self._startup_close_pending = True
        self.retry.run(f"closing open alerts ({actor})", write)
        return [a["id"] for a in closed]

    # ---- incidents: open alerts grouped by space -------------------------------------------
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

    def acknowledge_incident(self, space: str, operator: str, note: str | None = None) -> dict[str, Any]:
        """Acknowledge every member of the incident in a space, each through :meth:`acknowledge` (the same
        transition, audit row and console update as a single alert). Members already acknowledged are left as
        they are, so pressing twice is harmless. Returns the incident as it is afterwards."""
        current = self.incident(space)
        if current is None:
            raise AlertError("No open incident in that space.", 404)
        done, errors = 0, []
        for alert_id in current["alert_ids"]:
            a = self.get(alert_id)
            if a is None or a["status"] != "active":
                continue
            try:
                self.acknowledge(alert_id, operator, note)
                done += 1
            except AlertError as exc:
                if exc.status != 409:        # 409: someone else acknowledged it a moment ago
                    errors.append(exc)
        if errors and not done:
            raise errors[0]
        return self.incident(space) or {**current, "acknowledged": True}

    # ---- reads ---------------------------------------------------------------------
    def get(self, alert_id: str) -> dict[str, Any] | None:
        with self.db.read() as s:
            row = s.get(AlertRow, alert_id)
            if row is not None:
                out = self._dict(row)
                ev = s.get(EventRow, row.event_id)
                out["event_end_ts"] = ev.end_ts if ev else None
                return out
        with self._lock:
            pending = self.unsaved.get(alert_id)
        return dict(pending, storage_ok=False) if pending else None

    def list(self, status: str | None = None, hazard: str | None = None, limit: int = 100, offset: int = 0,
             since: float | None = None) -> list[dict[str, Any]]:
        with self.db.read() as s:
            q = select(AlertRow)
            if status:
                q = q.where(AlertRow.status == status)
            if hazard:
                q = q.where(AlertRow.hazard == hazard)
            if since is not None:
                q = q.where(AlertRow.updated_ts >= since)
            rows = [self._dict(r) for r in s.scalars(q.order_by(AlertRow.created_ts.desc()).limit(limit).offset(offset))]
        with self._lock:
            pending = [dict(a, storage_ok=False) for a in self.unsaved.values()
                       if (not status or a["status"] == status) and (not hazard or a["hazard"] == hazard)]
        have = {r["id"] for r in rows}
        return sorted([p for p in pending if p["id"] not in have] + rows, key=lambda a: -a["created_ts"])[:limit]

    def counts(self) -> dict[str, int]:
        with self.db.read() as s:
            rows = s.execute(select(AlertRow.status, func.count()).group_by(AlertRow.status)).all()
        out = {"active": 0, "acknowledged": 0, "resolved": 0}
        out.update({k: int(v) for k, v in rows})
        out["unsaved"] = len(self.unsaved)
        return out
