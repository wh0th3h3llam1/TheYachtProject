"""Unit handling. The database stores wire units from points.yaml (mostly SI);
conversion to display units is the API's job, per the schema's own rule:
"Units are the wire units; display conversion is the dashboard's job."
"""
from __future__ import annotations

import math

PA_PER_PSI = 6894.757
MS_PER_KN = 0.514444
M3S_TO_GPH = 264.172 * 3600


def k_to_f(k: float) -> float:
    return (k - 273.15) * 9 / 5 + 32


def f_to_k(f: float) -> float:
    return (f - 32) * 5 / 9 + 273.15


# wire unit -> (display unit, converter)
DISPLAY = {
    "K": ("°F", k_to_f),
    "Pa": ("psi", lambda v: v / PA_PER_PSI),
    "ratio": ("%", lambda v: v * 100),
    "rad": ("°", math.degrees),
    "m/s": ("kn", lambda v: v / MS_PER_KN),
    "m3/s": ("gal/h", lambda v: v * M3S_TO_GPH),
}


def to_display(unit: str | None, value: float | None) -> tuple[str | None, float | None]:
    if value is None or unit not in DISPLAY:
        return unit, value
    disp, fn = DISPLAY[unit]
    return disp, fn(value)
