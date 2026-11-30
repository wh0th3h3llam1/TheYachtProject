"""Signal K simulator: publishes the deltas a real boat would, until Signal K is aboard.

Same physics as the dashboard's offline mode, in wire units (K, Pa, m/s, rad,
ratio). Scenarios: anchor, cruise, full, fault. The fault scenario raises the
starboard right-bank EGT and pulls one battery of the shared genset start bank
low, which should trip EGT_HIGH / EGT_SPLIT and the BMS IMBALANCE rule.
"""
from __future__ import annotations

import asyncio
import math
import random
from datetime import datetime, timezone
from typing import Awaitable, Callable

from ..units import PA_PER_PSI, MS_PER_KN, f_to_k

SCENARIOS = {
    "anchor": {"rpm": (0, 0), "gens": (0.42, 0.0), "hdg": 212, "rudder": 0},
    "cruise": {"rpm": (1650, 1650), "gens": (0.55, 0.0), "hdg": 318, "rudder": 2},
    "full":   {"rpm": (2350, 2350), "gens": (0.62, 0.30), "hdg": 322, "rudder": -4},
    "fault":  {"rpm": (1650, 1500), "gens": (0.55, 0.0), "hdg": 318, "rudder": 6, "fault": True},
}
KN_PER_RPM = 0.00582          # ~9.6 kn at 1,650 rpm


def _n(a: float) -> float:
    return random.uniform(-a, a)


class Simulator:
    def __init__(self, emit: Callable[[dict], Awaitable[object]], scenario: str = "cruise", hz: float = 1.0,
                 speedup: float = 60.0):
        self.emit = emit
        self.scenario = scenario
        self.dt = 1.0 / hz
        self.speedup = speedup       # tanks drain this many times faster, so a demo shows movement
        self.t = 0.0
        self.eng = {s: {"rpm": 1650.0, "egt": [705.0, 700.0], "jw": 178.0, "oil": 55.0, "hours": h}
                    for s, h in (("port", 6412.4), ("starboard", 6398.9))}
        self.gen = [{"load": 0.55, "hours": 3120.0}, {"load": 0.0, "hours": 2988.5}]
        self.kn, self.hdg, self.rudder = 9.6, 318.0, 2.0
        self.lat, self.lon = 37.806, -122.42
        self.tanks = {"wingPort": 0.74, "wingStarboard": 0.71, "day": 0.66, "fresh": 0.58}
        self.banks = {"mainPort": 26.9, "mainStarboard": 26.8, "generators": 26.7}

    def set_scenario(self, name: str) -> None:
        if name not in SCENARIOS:
            raise ValueError(f"unknown scenario {name}; choose {', '.join(SCENARIOS)}")
        self.scenario = name

    def step(self) -> dict:
        sc = SCENARIOS[self.scenario]
        dt = self.dt
        self.t += dt
        vals: list[tuple[str, float]] = []
        add = lambda p, v: vals.append((p, v))
        for i, side in enumerate(("port", "starboard")):
            e = self.eng[side]
            tgt = sc["rpm"][i]
            e["rpm"] += (tgt - e["rpm"]) * (1 - math.exp(-dt * 0.9))
            e["rpm"] = 0.0 if e["rpm"] < 5 else e["rpm"] + (_n(10) if tgt else 0)
            L = e["rpm"] / 2400
            run = e["rpm"] > 0
            e["oil"] += ((38 + 22 * L if run else 0) - e["oil"]) * 0.1
            e["jw"] += ((172 + 12 * L if run else 92) - e["jw"]) * 0.03
            egt_t = 380 + 640 * L if run else 120
            e["egt"][0] += (egt_t - e["egt"][0]) * 0.05
            e["egt"][1] += (egt_t - 6 - e["egt"][1]) * 0.05
            if sc.get("fault") and side == "starboard":
                e["egt"][1] += (1135 - e["egt"][1]) * 0.08
                e["jw"] += (203 - e["jw"]) * 0.03
            if run:
                e["hours"] += dt / 3600
            p = f"propulsion.{side}"
            add(f"{p}.rpm", e["rpm"])
            add(f"{p}.shaftRpm", e["rpm"] / 2)
            add(f"{p}.fuelSolenoid", 1.0 if run else 0.0)
            add(f"{p}.lubeOilPressure", (e["oil"] + _n(0.6)) * PA_PER_PSI)
            add(f"{p}.freshWaterTemp", f_to_k(e["jw"] + _n(0.3)))
            add(f"{p}.rawWaterInletTemp", f_to_k(61 + _n(0.2)))
            add(f"{p}.rawWaterExhaustTemp", f_to_k((98 + 18 * L if run else 62) + _n(0.5)))
            add(f"{p}.egt.left", f_to_k(e["egt"][0] + _n(6)))
            add(f"{p}.egt.right", f_to_k(e["egt"][1] + _n(6)))
            boost = (2 + 18 * L * L) if run else 0
            add(f"{p}.turboBoost.1", (boost + _n(0.3)) * PA_PER_PSI)
            add(f"{p}.turboBoost.2", (boost * 0.98 + _n(0.3)) * PA_PER_PSI)
            add(f"{p}.transmissionOilPressure", ((220 + 40 * L) if run else 0) * PA_PER_PSI)
            add(f"{p}.alternatorVolts", 27.8 + _n(0.1) if run else 0.0)
            add(f"{p}.alternatorAmps", (18 + 20 * L + _n(1)) if run else 0.0)
            add(f"{p}.hours", e["hours"])
        burn = 0.0
        for i, g in enumerate(self.gen):
            tgt = sc["gens"][i]
            g["load"] += (tgt - g["load"]) * 0.05
            if tgt == 0 and g["load"] < 0.03:
                g["load"] = 0.0
            on = g["load"] > 0
            base = f"electrical.generators.{i + 1}"
            add(f"{base}.rpm", 1800 + _n(4) if on else 0.0)
            if on:
                g["hours"] += dt / 3600
                kw = g["load"] * 20
                amps = kw * 1000 / (math.sqrt(3) * 440 * 0.9)
                for d in ("L1L2", "L2L3", "L3L1"):
                    add(f"{base}.acVoltsLineToLine.{d}", 440 + _n(3))
                for d in ("L1", "L2", "L3"):
                    add(f"{base}.acAmpsPerLine.{d}", amps + _n(0.6))
                add(f"{base}.frequency", 60 + _n(0.08))
                add(f"{base}.egt.cyl1", f_to_k(520 + 300 * g["load"] + _n(8)))
                add(f"{base}.egt.cyl2", f_to_k(515 + 300 * g["load"] + _n(8)))
                add(f"{base}.lubeOilPressure", (45 + _n(1)) * PA_PER_PSI)
                add(f"{base}.freshWaterTemp", f_to_k(176 + _n(0.5)))
            add(f"{base}.hours", g["hours"])
        avg_rpm = (self.eng["port"]["rpm"] + self.eng["starboard"]["rpm"]) / 2
        self.kn += (avg_rpm * KN_PER_RPM - self.kn) * 0.05
        self.kn = max(0.0, self.kn + (_n(0.04) if self.kn > 0.05 else 0))
        self.hdg = (self.hdg + (((sc["hdg"] - self.hdg + 540) % 360) - 180) * 0.02 + _n(0.15)) % 360
        self.rudder += (sc["rudder"] + math.sin(self.t * 0.4) * 2.2 - self.rudder) * 0.05
        dist_nm = self.kn * dt / 3600
        self.lat += dist_nm / 60 * math.cos(math.radians(self.hdg))
        self.lon += dist_nm / 60 * math.sin(math.radians(self.hdg)) / max(math.cos(math.radians(self.lat)), 0.1)
        add("navigation.speedOverGround", self.kn * MS_PER_KN)
        add("navigation.speedThroughWater", max(0.0, self.kn - 0.3) * MS_PER_KN)
        add("navigation.headingTrue", math.radians(self.hdg))
        add("navigation.position", {"latitude": self.lat, "longitude": self.lon})
        add("steering.rudderAngle", math.radians(self.rudder))
        add("environment.depth.belowTransducer", 42 + 6 * math.sin(self.t / 90) + _n(0.3))
        # fuel: 10 gph propulsion at cruise by cube law + 4 gph house when a genset runs
        burn = 10 * (self.kn / 9.6) ** 3 + (4 if any(g["load"] > 0 for g in self.gen) else 0)
        gal = burn * dt / 3600 * self.speedup
        self.tanks["day"] -= gal / 186 * 0.3
        self.tanks["wingPort"] -= gal / 920 * 0.35
        self.tanks["wingStarboard"] -= gal / 920 * 0.35
        if self.tanks["day"] < 0.35:                      # transfer pump tops up the day tank
            self.tanks["day"] += 0.002
            self.tanks["wingPort"] -= 0.002 * 186 / 920
        self.tanks["fresh"] = max(0.0, self.tanks["fresh"] - dt * 0.00002 * self.speedup / 60)
        add("tanks.fuel.wingPort.level", self.tanks["wingPort"])
        add("tanks.fuel.wingStarboard.level", self.tanks["wingStarboard"])
        add("tanks.fuel.day.level", self.tanks["day"])
        add("tanks.freshWater.main.level", self.tanks["fresh"])
        for name, consumers in (("mainPort", ["port"]), ("mainStarboard", ["starboard"]), ("generators", None)):
            charging = (self.eng[consumers[0]]["rpm"] > 0) if consumers else any(g["load"] > 0 for g in self.gen)
            self.banks[name] += ((27.5 if charging else 25.15) - self.banks[name]) * 0.02
            v = self.banks[name] + _n(0.02)
            mid = v / 2 + _n(0.01)
            if sc.get("fault") and name == "generators":
                mid = v / 2 - 0.52 + _n(0.02)
            add(f"electrical.dc.startBanks.{name}.voltage", v)
            add(f"electrical.dc.startBanks.{name}.midpoint", mid)
        add("ventilation.engineRoom.port.rpm", 1720 + _n(5) if avg_rpm > 0 else 0.0)
        add("ventilation.engineRoom.starboard.rpm", 1715 + _n(5) if avg_rpm > 0 else 0.0)
        return {
            "context": "vessels.self",
            "updates": [{
                "source": {"label": "eris-simulator"},
                "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                "values": [{"path": p, "value": v} for p, v in vals],
            }],
        }

    async def run(self, stop: asyncio.Event | None = None) -> None:
        stop = stop or asyncio.Event()
        while not stop.is_set():
            await self.emit(self.step())
            try:
                await asyncio.wait_for(stop.wait(), timeout=self.dt)
            except asyncio.TimeoutError:
                pass
