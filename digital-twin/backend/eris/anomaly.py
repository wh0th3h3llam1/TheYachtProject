"""Learned baselines: flag readings that drift before they cross a hard limit.

For each monitored path the twin keeps a running mean and variance (Welford)
per operating regime. The regime is the RPM band of the machine the path
belongs to, so 820°F EGT is normal at 1,650 rpm but suspicious at 900 rpm.

A reading is anomalous when |z| > Z_LIMIT for CONFIRM consecutive samples,
after at least MIN_N samples in that regime. Anomalous samples are not learned,
so a slow fault does not teach the baseline that it is normal.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

Z_LIMIT = 4.0
MIN_N = 120
CONFIRM = 5
RPM_BAND = 200

# path suffixes worth watching, under each machine
WATCH = ("egt.left", "egt.right", "egt.cyl1", "egt.cyl2", "lubeOilPressure", "freshWaterTemp",
         "rawWaterExhaustTemp", "turboBoost.1", "turboBoost.2", "transmissionOilPressure",
         "alternatorVolts", "fuelPressure", "frequency")
MACHINES = ("propulsion.port", "propulsion.starboard", "electrical.generators.1", "electrical.generators.2")


@dataclass
class Stat:
    n: int = 0
    mean: float = 0.0
    m2: float = 0.0

    def add(self, x: float) -> None:
        self.n += 1
        d = x - self.mean
        self.mean += d / self.n
        self.m2 += d * (x - self.mean)

    @property
    def std(self) -> float:
        return math.sqrt(self.m2 / (self.n - 1)) if self.n > 1 else 0.0


@dataclass
class Anomaly:
    path: str
    regime: str
    value: float
    mean: float
    std: float
    z: float


def regime_for(machine: str, state: dict[str, float]) -> str | None:
    rpm = state.get(f"{machine}.rpm")
    if rpm is None:
        return None
    if rpm < 300:
        return "stopped"
    lo = int(rpm // RPM_BAND) * RPM_BAND
    return f"{lo}-{lo + RPM_BAND}"


class Detector:
    def __init__(self) -> None:
        self.stats: dict[tuple[str, str], Stat] = {}
        self.streak: dict[str, int] = {}
        self.dirty: set[tuple[str, str]] = set()

    def load(self, rows: list[dict]) -> None:
        for r in rows:
            self.stats[(r["path"], r["regime"])] = Stat(r["n"], r["mean"], r["m2"])

    def dump_dirty(self) -> list[tuple]:
        rows = [(p, rg, s.n, s.mean, s.m2) for (p, rg) in self.dirty if (s := self.stats.get((p, rg)))]
        self.dirty.clear()
        return rows

    def observe(self, state: dict[str, float], changed: set[str]) -> list[Anomaly]:
        found = []
        for m in MACHINES:
            regime = regime_for(m, state)
            if regime is None or regime == "stopped":
                continue
            for suffix in WATCH:
                path = f"{m}.{suffix}"
                if path not in changed or path not in state:
                    continue
                x = state[path]
                st = self.stats.setdefault((path, regime), Stat())
                z = (x - st.mean) / st.std if st.n >= MIN_N and st.std > 1e-9 else 0.0
                if abs(z) > Z_LIMIT:
                    self.streak[path] = self.streak.get(path, 0) + 1
                    if self.streak[path] == CONFIRM:
                        found.append(Anomaly(path, regime, x, st.mean, st.std, z))
                    continue          # do not learn from anomalous samples
                self.streak[path] = 0
                st.add(x)
                self.dirty.add((path, regime))
        return found
