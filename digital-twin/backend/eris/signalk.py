"""Signal K delta parsing.

A Signal K delta looks like::

    {"context": "vessels.self",
     "updates": [{"source": {"label": "n2k-gateway"},
                  "timestamp": "2026-11-24T10:00:00.000Z",
                  "values": [{"path": "propulsion.port.rpm", "value": 1650}]}]}

`parse_delta` turns one delta into flat `Reading`s and splits off anything the
registry does not know (quarantined, never silently dropped).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from .registry import ALIASES, Point


@dataclass(frozen=True)
class Reading:
    time: datetime
    path: str
    value: float
    source: str = "signalk"


@dataclass(frozen=True)
class Rejected:
    path: str
    value: object
    source: str
    reason: str


def _ts(raw: str | None) -> datetime:
    if not raw:
        return datetime.now(timezone.utc)
    t = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _flatten(path: str, value) -> list[tuple[str, object]]:
    """Signal K sometimes sends objects (e.g. navigation.position)."""
    if isinstance(value, dict):
        out = []
        for k, v in value.items():
            out += _flatten(f"{path}.{k}", v)
        return out
    return [(path, value)]


def parse_delta(delta: dict, registry: dict[str, Point]) -> tuple[list[Reading], list[Rejected]]:
    ok: list[Reading] = []
    bad: list[Rejected] = []
    for upd in delta.get("updates", []):
        src = upd.get("$source") or (upd.get("source") or {}).get("label") or "signalk"
        t = _ts(upd.get("timestamp"))
        for item in upd.get("values", []):
            for path, value in _flatten(item.get("path", ""), item.get("value")):
                path = ALIASES.get(path, path)
                point = registry.get(path)
                if point is None:
                    bad.append(Rejected(path, value, src, "unknown path"))
                    continue
                if point.derived:
                    bad.append(Rejected(path, value, src, "derived path is computed by the twin"))
                    continue
                if isinstance(value, bool):
                    value = 1.0 if value else 0.0
                if not isinstance(value, (int, float)):
                    bad.append(Rejected(path, value, src, "value is not numeric"))
                    continue
                ok.append(Reading(t, path, float(value), src))
    return ok, bad
