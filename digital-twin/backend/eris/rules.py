"""Alarm rules.

- Battery rules run the professor's own BMS (`vendor/bms.py`, unchanged).
- Engine, genset and tank rules use the thresholds below. They are starting
  points from marine-diesel practice, not from the engine manuals; tune them
  against the VT900M / 2-71 / Twin Disc documentation and the boat's history.

An alarm opens once per (code, subject) and clears after `HOLD_S` seconds
without the condition recurring, so a flapping sensor does not spam events.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .units import PA_PER_PSI, k_to_f
from .vendor import bms

HOLD_S = 60

THRESHOLDS = {
    "lube_oil_min_psi": 25.0,        # while running above idle
    "running_rpm": 600.0,
    "coolant_warn_f": 200.0,
    "coolant_alarm_f": 210.0,
    "egt_warn_f": 1100.0,
    "egt_split_f": 150.0,            # bank-to-bank difference, VT900M is a V8
    "egt_split_min_rpm": 1000.0,
    "raw_water_exhaust_warn_f": 140.0,  # exhaust mixer outlet: high = raw-water flow loss
    "gen_hz_low": 58.5, "gen_hz_high": 61.5,
    "gen_v_spread_pct": 3.0,
    "day_tank_warn": 0.25,
    "fresh_water_warn": 0.15,
}

BANK_CONSUMERS = {
    "mainPort": ["propulsion.port.rpm"],
    "mainStarboard": ["propulsion.starboard.rpm"],
    "generators": ["electrical.generators.1.rpm", "electrical.generators.2.rpm"],
}


@dataclass
class Finding:
    code: str
    severity: str        # advisory | warn | alarm
    subject: str
    message: str
    data: dict


class RuleEngine:
    def __init__(self) -> None:
        self.banks = bms.make_banks()
        self.last_seen: dict[tuple[str, str], datetime] = {}
        self.open: set[tuple[str, str]] = set()

    # ---- evaluation -------------------------------------------------------
    def evaluate(self, state: dict[str, float], t: datetime, changed: set[str]) -> list[Finding]:
        found: list[Finding] = []
        found += self._batteries(state, t, changed)
        found += self._engines(state)
        found += self._gensets(state)
        found += self._tanks(state)
        for f in found:
            self.last_seen[(f.code, f.subject)] = t
        return found

    def to_clear(self, t: datetime) -> list[tuple[str, str]]:
        """Open alarms whose condition has not recurred for HOLD_S."""
        out = []
        for key in list(self.open):
            seen = self.last_seen.get(key)
            if seen is None or (t - seen).total_seconds() > HOLD_S:
                out.append(key)
                self.open.discard(key)
        return out

    # ---- batteries: vendor/bms.py ------------------------------------------
    def _batteries(self, state, t, changed) -> list[Finding]:
        out = []
        for name, bank in self.banks.items():
            vpath = f"electrical.dc.startBanks.{name}.voltage"
            if vpath not in changed or vpath not in state:
                continue
            mid = state.get(f"electrical.dc.startBanks.{name}.midpoint")
            temp = state.get(f"electrical.dc.startBanks.{name}.temp")
            engine_on = any((state.get(p) or 0) > 300 for p in BANK_CONSUMERS[name])
            for a in bank.sample(t.timestamp(), state[vpath], midpoint_v=mid,
                                 engine_on=engine_on, temp_k=temp):
                sev = {"alarm": "alarm", "warn": "warn", "advisory": "advisory"}.get(a["severity"], "warn")
                data = {k: v for k, v in a.items() if k not in ("bank", "code", "severity")}
                out.append(Finding(a["code"], sev, f"startBank.{name}", _bank_msg(a, name), data))
        return out

    def bank_soc(self) -> dict[str, float]:
        return {n: b.soc for n, b in self.banks.items() if b.soc is not None}

    # ---- mains -------------------------------------------------------------
    def _engines(self, s) -> list[Finding]:
        T, out = THRESHOLDS, []
        for side in ("port", "starboard"):
            p = f"propulsion.{side}"
            rpm = s.get(f"{p}.rpm") or 0
            name = f"{side.capitalize()} main"
            oil = s.get(f"{p}.lubeOilPressure")
            if rpm > T["running_rpm"] and oil is not None and oil / PA_PER_PSI < T["lube_oil_min_psi"]:
                out.append(Finding("LUBE_OIL_LOW", "alarm", p, f"{name}: lube oil {oil / PA_PER_PSI:.0f} psi at {rpm:.0f} rpm",
                                   {"psi": round(oil / PA_PER_PSI, 1), "rpm": round(rpm)}))
            jw = s.get(f"{p}.freshWaterTemp")
            if jw is not None:
                f = k_to_f(jw)
                if f > T["coolant_alarm_f"]:
                    out.append(Finding("COOLANT_HIGH", "alarm", p, f"{name}: jacket water {f:.0f}°F", {"f": round(f)}))
                elif f > T["coolant_warn_f"]:
                    out.append(Finding("COOLANT_HIGH", "warn", p, f"{name}: jacket water {f:.0f}°F", {"f": round(f)}))
            left, right = s.get(f"{p}.egt.left"), s.get(f"{p}.egt.right")
            if left is not None and right is not None:
                lf, rf = k_to_f(left), k_to_f(right)
                hot = max(lf, rf)
                if hot > T["egt_warn_f"]:
                    bank = "right" if rf >= lf else "left"
                    out.append(Finding("EGT_HIGH", "warn", f"{p}.egt.{bank}", f"{name}: {bank} bank EGT {hot:.0f}°F",
                                       {"left_f": round(lf), "right_f": round(rf)}))
                if rpm > T["egt_split_min_rpm"] and abs(lf - rf) > T["egt_split_f"]:
                    out.append(Finding("EGT_SPLIT", "warn", p, f"{name}: EGT banks differ by {abs(lf - rf):.0f}°F",
                                       {"left_f": round(lf), "right_f": round(rf), "rpm": round(rpm)}))
            rw = s.get(f"{p}.rawWaterExhaustTemp")
            if rpm > T["running_rpm"] and rw is not None and k_to_f(rw) > T["raw_water_exhaust_warn_f"]:
                out.append(Finding("RAW_WATER_FLOW", "warn", p,
                                   f"{name}: exhaust mixer {k_to_f(rw):.0f}°F, check raw-water strainer and impeller",
                                   {"f": round(k_to_f(rw))}))
        return out

    # ---- gensets: delta bus, line-to-line only -----------------------------
    def _gensets(self, s) -> list[Finding]:
        T, out = THRESHOLDS, []
        for g in ("1", "2"):
            p = f"electrical.generators.{g}"
            if (s.get(f"{p}.rpm") or 0) < 300:
                continue
            hz = s.get(f"{p}.frequency")
            if hz is not None and not (T["gen_hz_low"] <= hz <= T["gen_hz_high"]):
                out.append(Finding("GEN_FREQUENCY", "warn", p, f"Genset {g}: {hz:.2f} Hz", {"hz": round(hz, 2)}))
            vs = [s.get(f"{p}.acVoltsLineToLine.{d}") for d in ("L1L2", "L2L3", "L3L1")]
            if all(v is not None for v in vs) and min(vs) > 0:
                spread = (max(vs) - min(vs)) / (sum(vs) / 3) * 100
                if spread > T["gen_v_spread_pct"]:
                    out.append(Finding("GEN_VOLT_IMBALANCE", "warn", p,
                                       f"Genset {g}: line-to-line volts differ by {spread:.1f}%",
                                       {"volts": [round(v) for v in vs]}))
        return out

    def _tanks(self, s) -> list[Finding]:
        T, out = THRESHOLDS, []
        day = s.get("tanks.fuel.day.level")
        if day is not None and day < T["day_tank_warn"]:
            out.append(Finding("TANK_LOW", "warn", "tanks.fuel.day", f"Day tank at {day * 100:.0f}%, transfer from a wing tank",
                               {"level": round(day, 3)}))
        fw = s.get("tanks.freshWater.main.level")
        if fw is not None and fw < T["fresh_water_warn"]:
            out.append(Finding("TANK_LOW", "warn", "tanks.freshWater.main", f"Fresh water at {fw * 100:.0f}%",
                               {"level": round(fw, 3)}))
        return out


def _bank_msg(a: dict, name: str) -> str:
    label = {"mainPort": "port main", "mainStarboard": "starboard main", "generators": "shared genset"}[name]
    code = a["code"]
    if code == "IMBALANCE":
        return (f"Start bank ({label}): midpoint {a['midpoint']:.2f} V vs {a['half']:.2f} V expected. "
                "One battery of the series pair is failing.")
    if code == "LOW_VOLTS":
        return f"Start bank ({label}): rested voltage {a['v']:.2f} V"
    if code == "CHARGE_FAIL":
        return f"Start bank ({label}): {a['v']:.2f} V after 5 min running. Alternator or regulator problem."
    if code == "SAG_TREND":
        return f"Start bank ({label}): cranking minimum {a['latest']} V vs baseline {a['baseline']} V"
    return f"Start bank ({label}): {code}"
