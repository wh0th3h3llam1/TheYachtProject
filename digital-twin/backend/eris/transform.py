"""Derived channels, computed from the live state after each ingest batch.

Every constant here comes from ahb-sjsu/eris (points.yaml performance block,
software/analysis/efficiency.py and trim_regime.py). Estimates are named as
estimates; when real fuel-flow meters report, the measured value wins.
"""
from __future__ import annotations

import math
from datetime import datetime

from .registry import capacities
from .signalk import Reading
from .units import M3S_TO_GPH, MS_PER_KN

LWL_FT = 78.0                 # points.yaml hull.lwl_ft
FT_TO_M = 0.3048
G = 9.80665
CRUISE_KT = 9.6               # points.yaml performance.cruise.speed_kts
CRUISE_BURN_GPH = 14.0        # both mains + house load at cruise
HOUSE_LOAD_GPH = 4.0          # efficiency.py: non-propulsion share of the 14
RESERVE = 0.10                # efficiency.py reports range at 10% reserve


def froude(kn: float) -> float:
    return kn * MS_PER_KN / math.sqrt(G * LWL_FT * FT_TO_M)


def estimate_burn_gph(kn: float, gensets_running: int) -> float:
    """Propeller-law estimate anchored at the owner's 9.6 kt / 14 gph cruise point."""
    prop = (CRUISE_BURN_GPH - HOUSE_LOAD_GPH) * (kn / CRUISE_KT) ** 3 if kn > 0.3 else 0.0
    house = HOUSE_LOAD_GPH if gensets_running else 0.0
    return prop + house


def derive(state: dict[str, float], t: datetime) -> list[Reading]:
    """state = latest wire-unit value per path. Returns new derived readings."""
    out: list[Reading] = []

    def put(path: str, value: float | None) -> None:
        if value is not None and math.isfinite(value):
            out.append(Reading(t, path, float(value), "twin"))
            state[path] = float(value)

    sog_ms = state.get("navigation.speedOverGround")
    kn = sog_ms / MS_PER_KN if sog_ms is not None else None
    if kn is not None:
        put("performance.froudeNumber", froude(kn))
        put("performance.speedLengthRatio", kn / math.sqrt(LWL_FT))

    # tank volumes: points.yaml says volume = level x capacity
    caps = capacities()
    fuel_total = 0.0
    have_fuel = False
    for tank, cap in caps.items():
        lvl = state.get(f"{tank}.level")
        if lvl is not None:
            put(f"{tank}.volume", lvl * cap)
            if tank.startswith("tanks.fuel."):
                fuel_total += lvl * cap
                have_fuel = True
    if have_fuel:
        put("tanks.fuel.totalVolume", fuel_total)

    # gensets: apparent power from line-to-line volts and line amps (delta bus)
    running = 0
    for g in ("1", "2"):
        base = f"electrical.generators.{g}"
        vs = [state.get(f"{base}.acVoltsLineToLine.{d}") for d in ("L1L2", "L2L3", "L3L1")]
        amps = [state.get(f"{base}.acAmpsPerLine.{d}") for d in ("L1", "L2", "L3")]
        if all(v is not None for v in vs + amps):
            put(f"{base}.apparentPower", math.sqrt(3) * (sum(vs) / 3) * (sum(amps) / 3) / 1000)
        if (state.get(f"{base}.rpm") or 0) > 300:
            running += 1

    # fuel burn: measured flow if both meters report, else the estimate
    flows = [state.get(f"propulsion.{s}.fuel.rate") for s in ("port", "starboard")]
    if all(f is not None for f in flows):
        burn = sum(flows) * M3S_TO_GPH + (HOUSE_LOAD_GPH if running else 0)
    elif kn is not None:
        burn = estimate_burn_gph(kn, running)
    else:
        burn = None
    if burn is not None:
        put("performance.fuelBurn", burn)
        if burn > 0.1 and kn is not None:
            put("performance.nmPerGallon", kn / burn)
        if have_fuel and burn > 0.1:
            endurance = fuel_total / burn
            put("performance.enduranceHours", endurance)
            if kn is not None:
                put("performance.rangeNm", endurance * kn * (1 - RESERVE))
    return out
