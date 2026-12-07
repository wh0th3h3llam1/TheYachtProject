"""Governor service: gathers the evidence, calls the pure decision function, records and
publishes the decision, and passes allowed actions to the actuator port.

Every request goes through here, whoever makes it: the rule proposer, the cloud or local
model, or an operator at the console. The service is the only writer of decisions.
"""
from __future__ import annotations

import logging
import threading
from typing import Any

from sqlalchemy import select

from ..db import Database, StorageError
from ..db.models import ActionRow, AlertRow, EventRow
from ..db.retry import RetryQueue
from ..schemas import T_ACTION_PROPOSED, T_APPROVAL, T_DECISION, T_EVENT_CONFIRMED, ConfirmedEvent, Decision, ProposedAction
from ..util import new_id, r3
from .actuators import ActuatorError
from .engine import LEVEL_ORDER, decide

log = logging.getLogger("eris_monitor.governor")
ALERTING_FLAGS = {"forged_statement", "unsigned_statement", "unknown_sensor", "revoked_key",
                  "future_dated_statement", "registry_mismatch", "approval_replay"}
FLAG_TEXT = {"forged_statement": "a statement whose signature does not verify", "unsigned_statement": "an unsigned statement",
             "unknown_sensor": "a statement from a sensor that is not registered", "revoked_key": "a statement from a revoked sensor",
             "future_dated_statement": "a statement dated in the future", "registry_mismatch": "a statement that contradicts the sensor registry",
             "approval_replay": "an approval that belongs to a different action"}


class GovernorError(RuntimeError):
    pass


class GovernorService:
    name = "governor"

    def __init__(self, bus, db: Database, graph, registry, clock, policy: dict[str, Any], signer, actuators=None,
                 telemetry_ok=None) -> None:
        self.bus, self.db, self.graph, self.registry, self.clock = bus, db, graph, registry, clock
        self.policy, self.signer, self.actuators = policy, signer, actuators
        self.telemetry_ok = telemetry_ok or (lambda: True)
        self.retry = RetryQueue("governor")
        self._lock = threading.RLock()
        self._security_raised: set[str] = set()
        self.counts = {"allow": 0, "hold": 0, "refuse": 0}

    def start(self) -> None:
        self.bus.subscribe(T_ACTION_PROPOSED, self._on_action, "governor.actions")

    def _on_action(self, topic: str, payload: dict[str, Any]) -> None:
        try:
            self.submit(payload)
        except GovernorError as exc:
            log.warning("rejected malformed action: %s", exc)

    # ---- evidence ----------------------------------------------------------------
    def _gather(self, action: dict[str, Any], now: float) -> tuple[list[dict], dict[str, Any]]:
        ctx: dict[str, Any] = {"operators": self.registry.operators(), "telemetry_ok": bool(self.telemetry_ok())}
        event_id = action.get("event_id")
        with self.db.read() as s:
            if not event_id and action.get("alert_id"):
                event_id = s.scalar(select(AlertRow.event_id).where(AlertRow.id == action["alert_id"]))
            ev = s.get(EventRow, event_id) if event_id else None
            if ev is not None:
                ctx["event_start"], ctx["event_end"] = ev.start_ts, ev.end_ts
        evidence: dict[str, dict] = {}
        if event_id:
            if ev is None:
                node = self.graph.node(event_id)
                if node and node["type"] == "event":
                    ctx["event_start"] = node["payload"].get("start_ts")
            level = ((self.policy["actions"].get(action.get("action")) or {}).get("impact")) or "advisory"
            spec = self.policy["levels"][level]
            since = None if spec.get("freshness") == "event_window" else now - float(spec["freshness_s"]) - 5.0
            # Fresh records first; for a refused request the older ones explain why (stale).
            for n in (self.graph.out(event_id, "derived_from", since=since, limit=300)
                      + self.graph.into(event_id, "supports", since=since, limit=300)):
                if n["type"] in ("statement", "sample"):
                    evidence[n["id"]] = n
            if since is not None and len(evidence) < 2:
                for n in (self.graph.out(event_id, "derived_from", limit=40) + self.graph.into(event_id, "supports", limit=40)):
                    if n["type"] in ("statement", "sample"):
                        evidence.setdefault(n["id"], n)
        cited = [str(c) for c in action.get("cited_evidence") or []]
        found = {n["id"]: n for n in self.graph.nodes(cited)}
        for cid in cited:
            evidence.setdefault(cid, found.get(cid) or {"id": cid, "type": None, "payload": None})
        return [{"id": k, "node_type": v.get("type"), "payload": v.get("payload")} for k, v in evidence.items()], ctx

    # ---- requests ----------------------------------------------------------------
    def submit(self, action: dict[str, Any]) -> dict[str, Any]:
        """Rule on a proposed action. Safe to call twice with the same action id."""
        try:
            action = ProposedAction.model_validate(action).model_dump()
        except Exception as exc:  # pydantic.ValidationError
            raise GovernorError(f"not a valid action request: {exc}") from exc
        with self._lock:
            with self.db.read() as s:
                row = s.get(ActionRow, action["id"])
                if row is not None and row.last_decision_id:
                    prior = self.graph.node(row.last_decision_id)
                    if prior:
                        return prior["payload"]
            nodes = [{"id": action["id"], "type": "action", "ts": action["ts"], "payload": action}]
            edges = []
            if action.get("alert_id"):
                edges.append((action["id"], "refers_to", action["alert_id"]))
            proposer_node = action.get("explanation_id") or action.get("alert_id")
            if proposer_node:
                edges.append((proposer_node, "proposes", action["id"]))
            self.retry.run(f"action {action['id']}", lambda: self.graph.add(nodes=nodes, edges=edges))
            return self._rule(action, approvals=[], hold_expires=None)

    def approve(self, action_id: str, operator: str, kind: str = "approve") -> dict[str, Any]:
        """Record an operator's approve / confirm / reject and rule again with fresh evidence."""
        return self.answer(action_id, operator, kind)[0]

    def answer(self, action_id: str, operator: str, kind: str = "approve") -> tuple[dict[str, Any], dict[str, Any]]:
        """:meth:`approve`, and with the signed decision a receipt for the person who answered: did their answer
        count, and if not, why (``approval_not_authorised``, ``approval_out_of_window``, or
        ``confirmation_by_other_operator`` when someone other than the approver pressed confirm)."""
        if kind not in ("approve", "confirm", "reject"):
            raise GovernorError("kind must be approve, confirm or reject")
        with self._lock:
            with self.db.read() as s:
                row = s.get(ActionRow, action_id)
                if row is None:
                    raise GovernorError("no such action")
                if row.state != "pending_approval":
                    raise GovernorError(f"action is {row.state}, not awaiting approval")
                action, expires = dict(row.payload), row.expires_ts
            now = self.clock.now()
            approval = {"id": new_id("apr"), "type": "approval", "source": f"operator:{operator}", "ts": r3(now),
                        "schema_version": "1.0", "action_id": action_id, "operator": operator, "kind": kind}
            self.graph.add(nodes=[{"id": approval["id"], "type": "approval", "ts": now, "payload": approval}],
                           edges=[(approval["id"], "refers_to", action_id)])
            self.bus.publish(T_APPROVAL, approval)
            approvals = [n["payload"] for n in self.graph.into(action_id, "refers_to", "approval")]
            decision = self._rule(action, approvals, expires)
            # A second person's "confirm" is not refused by the rules, it just is not the confirmation asked for.
            refused = next((r for r in decision.get("rejected") or [] if r.get("id") == approval["id"]), None)
            reason = refused.get("reason") if refused else None
            if reason is None and kind == "confirm" and decision.get("reason_code") == "awaiting_confirmation":
                reason = "confirmation_by_other_operator"
            return decision, {"id": approval["id"], "operator": operator, "kind": kind,
                              "counted": reason is None, "reason": reason}

    def tick(self) -> int:
        """Expire requests nobody answered. Returns how many expired."""
        self.retry.flush()
        now = self.clock.now()
        with self.db.read() as s:
            due = [(r.id, dict(r.payload), r.expires_ts) for r in s.scalars(
                select(ActionRow).where(ActionRow.state == "pending_approval", ActionRow.expires_ts < now))]
        n = 0
        for action_id, action, expires in due:
            with self._lock:
                approvals = [x["payload"] for x in self.graph.into(action_id, "refers_to", "approval")]
                self._rule(action, approvals, expires)
                n += 1
        return n

    # ---- core --------------------------------------------------------------------
    def _rule(self, action: dict[str, Any], approvals: list[dict], hold_expires: float | None) -> dict[str, Any]:
        now = self.clock.now()
        evidence, ctx = self._gather(action, now)
        if hold_expires is not None:
            ctx["hold_expires_ts"] = hold_expires
        draft = decide(action, evidence, approvals, self.registry.snapshot(), self.policy, now, ctx)
        decision = {"id": new_id("dec"), "type": "decision", "source": "governor", "ts": r3(now), "schema_version": "1.0",
                    "action_id": action["id"], "action": action["action"], "hazard": action.get("hazard"),
                    "space": action.get("space"), "alert_id": action.get("alert_id"),
                    "policy_version": str(self.policy.get("version", "")), **draft}
        for w in decision["witnesses"]:
            w["ts"], w["age_s"] = r3(w["ts"]), r3(w["age_s"])
        if decision.get("expires_ts") is not None:
            decision["expires_ts"] = r3(decision["expires_ts"])
        decision = Decision.model_validate(self.signer.sign(decision)).model_dump()
        high = decision["impact"] in LEVEL_ORDER[2:]

        def write() -> None:
            self.graph.add(
                nodes=[{"id": decision["id"], "type": "decision", "ts": now, "payload": decision}],
                edges=[(decision["id"], "decides", action["id"])]
                      + [(decision["id"], "refers_to", w["statement_id"]) for w in decision["witnesses"]])
            self._save_row(action, decision, now)

        if high and decision["outcome"] == "allow":
            try:
                write()
            except StorageError as exc:  # fail closed: an intervention needs a durable record
                decision.update(outcome="refuse", reason_code="record_unavailable",
                                reason=f"The decision could not be recorded ({exc}); nothing was done.")
                decision = self.signer.sign(decision)
                self.retry.run(f"decision {decision['id']}", write)
        else:
            self.retry.run(f"decision {decision['id']}", write)
        self.counts[decision["outcome"]] += 1
        self.bus.publish(T_DECISION, decision)
        if decision["outcome"] == "allow" and self.actuators is not None:
            try:
                self.actuators.execute(decision)
                self._set_state(action["id"], "executed")
            except ActuatorError as exc:
                log.error("actuator refused %s: %s", decision["id"], exc)
        self._maybe_security_alert(action, decision, now)
        return decision

    def _save_row(self, action: dict, decision: dict, now: float) -> None:
        state = {"allow": "allowed", "hold": "pending_approval"}.get(decision["outcome"],
                                                                   "expired" if decision["reason_code"] == "approval_expired" else "refused")
        with self.db.write() as s:
            row = s.get(ActionRow, action["id"])
            if row is None:
                row = ActionRow(id=action["id"], created_ts=action["ts"], alert_id=action.get("alert_id"),
                                event_id=action.get("event_id"), action=action["action"], hazard=action["hazard"],
                                space=action["space"], proposer=action["proposer"], payload=action, state=state,
                                updated_ts=now)
                s.add(row)
            row.impact, row.state, row.updated_ts = decision.get("impact"), state, now
            row.reason_code, row.reason = decision["reason_code"], decision["reason"]
            row.expires_ts = decision.get("expires_ts") if state == "pending_approval" else row.expires_ts
            row.last_decision_id = decision["id"]

    def _set_state(self, action_id: str, state: str) -> None:
        try:
            with self.db.write() as s:
                row = s.get(ActionRow, action_id)
                if row is not None:
                    row.state, row.updated_ts = state, self.clock.now()
        except StorageError:
            pass

    def _maybe_security_alert(self, action: dict, decision: dict, now: float) -> None:
        flags = sorted(set(decision.get("security_flags") or []) & ALERTING_FLAGS)
        if not flags or action["id"] in self._security_raised:
            return
        self._security_raised.add(action["id"])
        what = "; ".join(FLAG_TEXT[f] for f in flags)
        event = ConfirmedEvent(
            id=new_id("evt"), source="governor", ts=r3(now), hazard="security", space=action.get("space") or "vessel",
            sensor_id="governor", origin="security", start_ts=r3(now), peak_confidence=1.0,
            note=(f"A request for '{action['action']}' from {action.get('proposer')} was accompanied by {what}. "
                  f"The governor's decision was: {decision['outcome']}."),
            detectors=["governor"]).model_dump()
        event["security"] = {"action_id": action["id"], "decision_id": decision["id"], "flags": flags}
        self.bus.publish(T_EVENT_CONFIRMED, event)

    # ---- queries -----------------------------------------------------------------
    def pending(self) -> list[dict[str, Any]]:
        with self.db.read() as s:
            rows = s.scalars(select(ActionRow).where(ActionRow.state == "pending_approval").order_by(ActionRow.created_ts))
            out = [self._row(r) for r in rows]
        for a in out:
            a["approved_by"] = self._first_approver(a) if a["reason_code"] == "awaiting_confirmation" else None
        return out

    def _first_approver(self, a: dict[str, Any]) -> str | None:
        """Who gave the approval that a pending critical action now waits to have confirmed (operator id)."""
        try:
            decision = self.graph.node(a["last_decision_id"]) if a.get("last_decision_id") else None
            ids = ((decision or {}).get("payload") or {}).get("approvals") or []
            approval = self.graph.node(ids[0]) if ids else None
            return ((approval or {}).get("payload") or {}).get("operator")
        except Exception:  # noqa: BLE001 - a name on the screen must never stop the list of pending requests
            return None

    def actions(self, limit: int = 100, alert_id: str | None = None) -> list[dict[str, Any]]:
        with self.db.read() as s:
            q = select(ActionRow)
            if alert_id:
                q = q.where(ActionRow.alert_id == alert_id)
            return [self._row(r) for r in s.scalars(q.order_by(ActionRow.created_ts.desc()).limit(limit))]

    def action(self, action_id: str) -> dict[str, Any] | None:
        with self.db.read() as s:
            r = s.get(ActionRow, action_id)
            return self._row(r) if r else None

    def _row(self, r: ActionRow) -> dict[str, Any]:
        spec = self.policy["actions"].get(r.action) or {}
        return {"id": r.id, "alert_id": r.alert_id, "event_id": r.event_id, "action": r.action,
                "label": spec.get("label", r.action), "hazard": r.hazard, "space": r.space, "proposer": r.proposer,
                "impact": r.impact, "state": r.state, "reason_code": r.reason_code, "reason": r.reason,
                "expires_ts": r.expires_ts, "created_ts": r.created_ts, "updated_ts": r.updated_ts,
                "last_decision_id": r.last_decision_id, "rationale": (r.payload or {}).get("rationale", "")}

    def decisions_for(self, action_id: str) -> list[dict[str, Any]]:
        return [n["payload"] for n in self.graph.into(action_id, "decides", "decision")]
