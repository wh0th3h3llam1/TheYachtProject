"""The governor's decision function.

``decide`` is a pure function: the proposed action, the evidence records, the approvals, the
sensor registry and the policy go in, a decision comes out. It reads no clock, no database
and no network, so the same inputs always give the same decision and every rule can be
tested exhaustively.

What it enforces (the report's Table 7):

* Impact comes from the action catalogue. What the proposer claims is ignored.
* Only signed statements from registered, active, physical sensors are evidence. Anything a
  model wrote, anything unsigned, altered, from a revoked or unknown key, dated in the
  future, too old, from another space, or not actually showing the hazard is set aside,
  with the reason recorded.
* Witnesses are independent only if they are different physical sensors of different sensor
  types. Two detectors looking through one camera are one witness.
* Advisory and notify need one witness. Intervene and critical need two independent
  witnesses and a human: an approval for intervene, an approval plus a confirmation for
  critical. An unanswered request expires after the level's freshness window.

The decision depends only on the valid evidence. Adding invalid records can never turn a
refusal into an allow; it only adds security flags.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..signing import verify

LEVEL_ORDER = ("advisory", "notify", "intervene", "critical")
STATEMENT_TYPES = ("statement.detection", "statement.sample")
SECURITY_REASONS = {"bad_signature": "forged_statement", "unsigned": "unsigned_statement",
                    "unknown_sensor": "unknown_sensor", "revoked_key": "revoked_key",
                    "future_dated": "future_dated_statement", "registry_mismatch": "registry_mismatch",
                    "key_mismatch": "forged_statement"}


class PolicyError(ValueError):
    pass


def validate_policy(policy: dict[str, Any]) -> dict[str, Any]:
    """Fail loudly at start-up if the policy file is incomplete."""
    for key in ("version", "levels", "actions", "witness_rules"):
        if key not in policy:
            raise PolicyError(f"policy is missing '{key}'")
    for level in LEVEL_ORDER:
        if level not in policy["levels"]:
            raise PolicyError(f"policy is missing level '{level}'")
        spec = policy["levels"][level]
        if spec.get("freshness") != "event_window" and "freshness_s" not in spec:
            raise PolicyError(f"level '{level}' needs freshness_s or freshness: event_window")
        if spec.get("approval", "none") not in ("none", "approve", "approve_and_confirm"):
            raise PolicyError(f"level '{level}' has an unknown approval mode")
    for name, spec in policy["actions"].items():
        if spec.get("impact") not in LEVEL_ORDER:
            raise PolicyError(f"action '{name}' has unknown impact '{spec.get('impact')}'")
    for hazard, by_type in policy["witness_rules"].items():
        for sensor_type, rule in (by_type or {}).items():
            if "classes" in rule:
                continue
            quantities = rule.get("quantities")
            if not quantities:
                raise PolicyError(f"witness rule {hazard}/{sensor_type} names neither classes nor quantities")
            for quantity in quantities:
                if not sample_thresholds(rule, quantity):
                    raise PolicyError(f"witness rule {hazard}/{sensor_type}/{quantity} has no threshold")
    return policy


THRESHOLDS = ("above", "below", "rise", "drop")


def sample_thresholds(rule: dict, quantity: str) -> dict[str, float]:
    """The thresholds that apply to one quantity. ``quantities`` is either a mapping of
    quantity -> thresholds, or a plain list that shares the thresholds written on the rule."""
    quantities = rule.get("quantities")
    shared = {k: rule[k] for k in THRESHOLDS if rule.get(k) is not None}
    if isinstance(quantities, dict):
        own = quantities.get(quantity) or {}
        return {**shared, **{k: own[k] for k in THRESHOLDS if own.get(k) is not None}}
    return shared


@dataclass
class Checked:
    """One evidence record after validation."""

    id: str
    ok: bool
    reason: str = ""
    detail: str = ""
    sensor_id: str = ""
    physical_id: str = ""
    sensor_type: str = ""
    ts: float = 0.0
    stale: bool = False  # valid in every respect except age
    summary: str = ""
    strength: float = 0.0


def supports(policy: dict, hazard: str, sensor_type: str, st: dict) -> tuple[bool, str, float]:
    """Does this statement actually show the hazard? Returns (yes/no, description, strength)."""
    rule = (policy["witness_rules"].get(hazard) or {}).get(sensor_type)
    if not rule:
        return False, f"a {sensor_type} sensor is not a witness of {hazard}", 0.0
    if st.get("type") == "statement.detection":
        cls, conf = st.get("cls"), float(st.get("confidence") or 0.0)
        if "classes" not in rule:
            return False, f"no detection rule for {sensor_type}", 0.0
        if cls not in rule["classes"]:
            return False, f"detection class '{cls}' does not show {hazard}", 0.0
        if conf < float(rule.get("min_confidence", 0.0)):
            return False, f"confidence {conf:.2f} is below {rule.get('min_confidence')}", 0.0
        return True, f"{cls} detected at {conf:.2f} by {st.get('detector')}", conf
    quantity, value, base = st.get("quantity"), st.get("value"), st.get("baseline")
    if "quantities" not in rule or quantity not in rule["quantities"] or value is None:
        return False, f"quantity '{quantity}' is not a witness of {hazard}", 0.0
    limit = sample_thresholds(rule, quantity)
    value = float(value)
    unit = st.get("unit") or ""
    if "above" in limit and value >= float(limit["above"]):
        return True, f"{quantity} at {value:g} {unit} (limit {float(limit['above']):g})", 1.0
    if "below" in limit and value <= float(limit["below"]):
        return True, f"{quantity} at {value:g} {unit} (limit {float(limit['below']):g})", 1.0
    if base is not None:
        base = float(base)
        if "rise" in limit and value - base >= float(limit["rise"]):
            return True, f"{quantity} at {value:g} {unit}, {value - base:+.1f} against its baseline {base:g}", 1.0
        if "drop" in limit and base - value >= float(limit["drop"]):
            return True, f"{quantity} at {value:g} {unit}, {value - base:+.1f} against its baseline {base:g}", 1.0
    return False, f"{quantity} at {value:g} {unit} is within its normal range", 0.0


def _check(item: dict, action: dict, registry: dict, policy: dict, now: float, window: tuple[float, float] | None,
           max_age: float | None) -> Checked:
    sid = str(item.get("id"))
    st = item.get("payload")
    ntype = item.get("node_type")
    if st is None or ntype is None:
        return Checked(sid, False, "unknown_record", "no such record")
    if ntype in ("explanation", "action", "decision", "alert", "event", "passage", "approval", "evidence") \
            or st.get("type") not in STATEMENT_TYPES:
        if ntype == "explanation" or str(st.get("source", "")).startswith("llm") or st.get("derived"):
            return Checked(sid, False, "model_derived", "produced by a model, not by a sensor")
        return Checked(sid, False, "not_a_statement", f"a {ntype or st.get('type')} record is not sensor evidence")
    if st.get("derived"):
        return Checked(sid, False, "model_derived", "marked as derived, not a direct sensor reading")
    sensor_id = str(st.get("sensor_id") or "")
    if not st.get("sig"):
        return Checked(sid, False, "unsigned", "statement carries no signature", sensor_id=sensor_id)
    reg = registry.get(sensor_id)
    if reg is None:
        return Checked(sid, False, "unknown_sensor", f"sensor '{sensor_id}' is not in the registry", sensor_id=sensor_id)
    base = dict(sensor_id=sensor_id, physical_id=str(reg.get("physical_id") or sensor_id),
                sensor_type=str(reg.get("sensor_type") or ""), ts=float(st.get("ts") or 0.0))
    if reg.get("status", "active") != "active":
        return Checked(sid, False, "revoked_key", f"sensor '{sensor_id}' is revoked", **base)
    if reg.get("key_id") and st.get("key_id") and st["key_id"] != reg["key_id"]:
        return Checked(sid, False, "key_mismatch", "signed with a key that is not the registered one", **base)
    if not verify(str(reg.get("public_key") or ""), st):
        return Checked(sid, False, "bad_signature", "signature does not match the statement", **base)
    if base["sensor_type"] in (policy.get("non_witness_types") or ()):
        return Checked(sid, False, "model_derived", f"a '{base['sensor_type']}' source is never a witness", **base)
    if st.get("space") != reg.get("space"):
        return Checked(sid, False, "registry_mismatch", "statement claims a space the sensor is not installed in", **base)
    if reg.get("space") != action.get("space"):
        return Checked(sid, False, "wrong_space", f"sensor is in '{reg.get('space')}', not '{action.get('space')}'", **base)
    ok, why, strength = supports(policy, str(action.get("hazard")), base["sensor_type"], st)
    if not ok:
        return Checked(sid, False, "not_supporting", why, **base)
    ts = base["ts"]
    if ts > now + float(policy.get("future_tolerance_s", 2.0)):
        return Checked(sid, False, "future_dated", f"dated {ts - now:.1f} s in the future", **base)
    if window is not None:
        if not (window[0] <= ts <= window[1]):
            return Checked(sid, False, "stale", "outside the event window", stale=True, summary=why, strength=strength, **base)
    elif max_age is not None and now - ts > max_age:
        return Checked(sid, False, "stale", f"{now - ts:.0f} s old; the limit is {max_age:.0f} s", stale=True,
                       summary=why, strength=strength, **base)
    return Checked(sid, True, summary=why, strength=strength, **base)


def _matching(items: list[Checked], distinct_types: bool) -> list[Checked]:
    """Largest set of mutually independent witnesses.

    With ``distinct_types`` the set must use pairwise different physical sensors and pairwise
    different sensor types (maximum bipartite matching between the two). Otherwise different
    physical sensors are enough.
    """
    best: dict[tuple[str, str], Checked] = {}
    for it in sorted(items, key=lambda c: (-c.strength, -c.ts, c.id)):
        best.setdefault((it.physical_id, it.sensor_type), it)
    if not distinct_types:
        per_phys: dict[str, Checked] = {}
        for (phys, _), it in best.items():
            per_phys.setdefault(phys, it)
        return [per_phys[k] for k in sorted(per_phys)]
    by_phys: dict[str, list[str]] = {}
    for phys, typ in sorted(best):
        by_phys.setdefault(phys, []).append(typ)
    match_type: dict[str, str] = {}  # sensor type -> physical sensor

    def augment(phys: str, seen: set[str]) -> bool:
        for typ in by_phys[phys]:
            if typ in seen:
                continue
            seen.add(typ)
            if typ not in match_type or augment(match_type[typ], seen):
                match_type[typ] = phys
                return True
        return False

    for phys in sorted(by_phys):
        augment(phys, set())
    return [best[(phys, typ)] for typ, phys in sorted(match_type.items())]


def _level_window(policy: dict, level: str, now: float, context: dict) -> tuple[tuple[float, float] | None, float | None]:
    spec = policy["levels"][level]
    if spec.get("freshness") == "event_window":
        ew = policy.get("event_window") or {}
        start = context.get("event_start")
        if start is None:
            return None, float(ew.get("no_event_freshness_s", 300.0))
        end = context.get("event_end")
        if end is not None and now - float(end) > float(ew.get("post_s", 600.0)):
            return (0.0, -1.0), None  # the event is too long over: nothing is inside the window
        return (float(start) - float(ew.get("pre_s", 30.0)), now), None
    return None, float(spec["freshness_s"])


def _describe(w: Checked, now: float) -> dict[str, Any]:
    return {"statement_id": w.id, "sensor_id": w.sensor_id, "physical_id": w.physical_id,
            "sensor_type": w.sensor_type, "ts": w.ts, "age_s": round(max(0.0, now - w.ts), 3), "summary": w.summary}


@dataclass
class Draft:
    outcome: str
    reason_code: str
    reason: str
    impact: str | None = None
    witnesses: list[dict] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)
    required: dict = field(default_factory=dict)
    independent_witnesses: int = 0
    fallback_action: str | None = None
    approvals: list[str] = field(default_factory=list)
    expires_ts: float | None = None
    security_flags: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


