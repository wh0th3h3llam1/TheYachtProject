"""Point registry: the twin's data contract.

Flattens ahb-sjsu/eris `schema/points.yaml` into one entry per Signal K-style
path, e.g. ``propulsion.port.egt.left`` or
``electrical.generators.1.acVoltsLineToLine.L1L2``. Ingest accepts only paths
in this registry; everything else goes to quarantine.

Rules for the walk:
- a leaf is a mapping with ``unit`` or ``type``;
- ``dims: [a, b]`` expands a leaf into one path per dimension;
- the segments ``points`` and ``derived`` are structural and are dropped
  (``derived`` marks the leaf as computed by the twin, not sensed);
- ``sensed: false`` marks a candidate sensor that does not exist aboard yet.

A few standard Signal K navigation paths are added because points.yaml lists
them as a known gap that "arrives free with any N2K gateway".
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml

VENDORED = Path(__file__).parent / "vendor" / "points.yaml"

# Top-level sections of points.yaml that hold telemetry (besides `points`).
EXTRA_SECTIONS = ("firePump", "hydraulics", "freshWater")
SKIP_KEYS = {"model", "rating_kw", "nominal_v", "arrangement", "note", "desc",
             "capacity_gal", "location", "driver", "status", "serves",
             "strainers", "common_mode", "source", "components", "piping",
             "heat_source", "suction", "medium", "stations"}


@dataclass(frozen=True)
class Point:
    path: str
    unit: str | None
    kind: str = "number"          # number | bool
    description: str = ""
    sensed: bool = True           # False = candidate sensor, not fitted yet
    derived: bool = False         # computed by the twin
    origin: str = "points.yaml"   # or "signalk-standard" / "twin"
    meta: dict = field(default_factory=dict, compare=False, hash=False)

    @property
    def group(self) -> str:
        return self.path.split(".")[0]


# Standard Signal K paths (SI units) the twin uses but points.yaml v0.1 lists as a gap.
STANDARD = [
    Point("navigation.speedOverGround", "m/s", description="SOG", origin="signalk-standard"),
    Point("navigation.speedThroughWater", "m/s", description="STW", origin="signalk-standard"),
    Point("navigation.headingTrue", "rad", description="heading, true", origin="signalk-standard"),
    Point("navigation.position.latitude", "deg", origin="signalk-standard"),
    Point("navigation.position.longitude", "deg", origin="signalk-standard"),
    Point("environment.depth.belowTransducer", "m", origin="signalk-standard"),
    Point("environment.wind.speedApparent", "m/s", origin="signalk-standard"),
    Point("propulsion.port.fuel.rate", "m3/s", description="fuel flow, port main", origin="signalk-standard", sensed=False),
    Point("propulsion.starboard.fuel.rate", "m3/s", description="fuel flow, stbd main", origin="signalk-standard", sensed=False),
]

# Channels the twin computes and publishes back (see transform.py).
TWIN_DERIVED = [
    Point("performance.froudeNumber", "1", description="Fn at LWL 78 ft", derived=True, origin="twin"),
    Point("performance.speedLengthRatio", "kn/ft^0.5", derived=True, origin="twin"),
    Point("performance.fuelBurn", "gal/h", description="combined burn, estimated until flow meters fit", derived=True, origin="twin"),
    Point("performance.nmPerGallon", "nm/gal", derived=True, origin="twin"),
    Point("tanks.fuel.totalVolume", "gal", derived=True, origin="twin"),
    Point("performance.enduranceHours", "h", derived=True, origin="twin"),
    Point("performance.rangeNm", "nm", description="10% reserve", derived=True, origin="twin"),
    Point("electrical.generators.1.apparentPower", "kVA", description="sqrt(3) x mean V(L-L) x mean A", derived=True, origin="twin"),
    Point("electrical.generators.2.apparentPower", "kVA", description="sqrt(3) x mean V(L-L) x mean A", derived=True, origin="twin"),
]

# Standard Signal K spellings accepted on the wire, mapped to registry paths.
ALIASES = {
    "steering.rudderAngle": "hydraulics.consumers.steering.rudderAngle",
}


def _is_leaf(node: dict) -> bool:
    return isinstance(node, dict) and ("unit" in node or "type" in node)


def _walk(node, prefix: list[str], derived: bool, out: list[Point]) -> None:
    if not isinstance(node, dict):
        return
    if _is_leaf(node):
        base = ".".join(prefix)
        unit = node.get("unit")
        kind = "bool" if node.get("type") == "bool" else "number"
        common = dict(unit=unit, kind=kind, description=str(node.get("desc", "")),
                      sensed=node.get("sensed", True) is not False, derived=derived)
        meta = {k: v for k, v in node.items() if k in ("nominal", "from", "custom")}
        dims = node.get("dims")
        if dims:
            for d in dims:
                out.append(Point(f"{base}.{d}", meta=meta, **common))
        else:
            out.append(Point(base, meta=meta, **common))
        return
    for key, child in node.items():
        key = str(key)
        if key in SKIP_KEYS or key == "<<":
            continue
        if key == "points":
            _walk(child, prefix, derived, out)
        elif key == "derived":
            _walk(child, prefix, True, out)
        elif key in ("alarms",):          # codes list, published as events
            continue
        else:
            _walk(child, prefix + [key], derived, out)


@lru_cache(maxsize=4)
def load(path: str | None = None) -> dict[str, Point]:
    doc = yaml.safe_load(Path(path or VENDORED).read_text())
    out: list[Point] = []
    _walk(doc.get("points", {}), [], False, out)
    for section in EXTRA_SECTIONS:
        if section in doc:
            _walk(doc[section], [section], False, out)
    out += STANDARD + TWIN_DERIVED
    reg: dict[str, Point] = {}
    for p in out:
        reg.setdefault(p.path, p)
    return reg


def capacities(path: str | None = None) -> dict[str, float]:
    """Tank capacities in gallons, keyed by tank path (e.g. tanks.fuel.wingPort)."""
    doc = yaml.safe_load(Path(path or VENDORED).read_text())
    caps: dict[str, float] = {}
    for kind, tanks in doc["points"]["tanks"].items():
        for name, t in tanks.items():
            if isinstance(t, dict) and "capacity_gal" in t:
                caps[f"tanks.{kind}.{name}"] = float(t["capacity_gal"])
    return caps
