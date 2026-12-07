"""Actuator port.

Nothing on board is actually switched: every actuator is simulated and only logs the command
it would have sent. The port still behaves like the real boundary would. It refuses anything
that is not an ``allow`` decision carrying a valid governor signature, and it executes each
decision at most once, so a replayed or hand-written decision does nothing.
"""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select

from ..db import Database, StorageError
from ..db.models import ActuatorLog
from ..schemas import T_ACTUATOR
from ..signing import verify

log = logging.getLogger("eris_monitor.actuators")


class ActuatorError(RuntimeError):
    pass


class SimulatedActuators:
    def __init__(self, db: Database, bus, clock, governor_public_key: str, policy: dict[str, Any]) -> None:
        self.db, self.bus, self.clock = db, bus, clock
        self.governor_public_key = governor_public_key
        self.policy = policy
        self.refused = 0

    def execute(self, decision: dict[str, Any]) -> dict[str, Any]:
        if decision.get("outcome") != "allow":
            self.refused += 1
            raise ActuatorError("the decision does not allow this action")
        if not verify(self.governor_public_key, decision):
            self.refused += 1
            raise ActuatorError("the decision is not signed by the governor")
        label = ((self.policy.get("actions") or {}).get(decision["action"]) or {}).get("label", decision["action"])
        command = {"action": decision["action"], "label": label, "space": decision.get("space"),
                   "alert_id": decision.get("alert_id"), "simulated": True}
        ts = self.clock.now()
        try:
            with self.db.write() as s:
                if s.scalar(select(ActuatorLog.id).where(ActuatorLog.decision_id == decision["id"])) is not None:
                    self.refused += 1
                    raise ActuatorError("this decision has already been executed")
                s.add(ActuatorLog(ts=ts, decision_id=decision["id"], action_id=decision["action_id"],
                                  action=decision["action"], space=decision.get("space") or "", command=command,
                                  result="simulated"))
        except StorageError as exc:
            # No durable record, no action.
            self.refused += 1
            raise ActuatorError(f"could not record the command: {exc}") from exc
        msg = {"ts": ts, "decision_id": decision["id"], "action_id": decision["action_id"], **command, "result": "simulated"}
        self.bus.publish(T_ACTUATOR, msg)
        log.info("actuator (simulated): %s in %s", label, decision.get("space"))
        return msg

    def history(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.db.read() as s:
            rows = s.scalars(select(ActuatorLog).order_by(ActuatorLog.ts.desc()).limit(limit))
            return [{"ts": r.ts, "decision_id": r.decision_id, "action_id": r.action_id, "action": r.action,
                     "space": r.space, "command": r.command, "result": r.result} for r in rows]
