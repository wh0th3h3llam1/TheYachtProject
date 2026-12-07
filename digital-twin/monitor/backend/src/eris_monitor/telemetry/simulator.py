"""A small physical model of an engine room, standing in for the vessel we do not have.

No ship was available to this project, so the telemetry on the console comes from this model:
one or more engines and the spaces they stand in, with the couplings that matter for the
hazards being watched. Raw-water flow follows engine speed, a blocked strainer starves the
cooler and the coolant and exhaust run hot, oil pressure follows load and oil temperature, a
fire heats the air and fills it with smoke, water coming in raises the bilge. Every channel
answers a change through a first-order lag, as a real one does.

It is a stand-in, not a validated engine model. The numbers are those of a small marine
diesel in round figures and the thermal time constants are short, so that a fault develops
in a minute rather than ten. Anything measured on it is labelled as simulated wherever it is
reported. The detectors never see inside it: they get the same signed readings a gateway on
a real vessel would send.

Faults come in two kinds. A *process* fault changes the machine (``raw_water_blockage``,
``oil_leak``, ``bearing_wear``, ``overload``, ``fire``, ``smoke``, ``flooding``). A *sensor*
fault changes only what one sensor reports (``stuck``, ``dropout``, ``drift``, ``spike``,
``noisy``). The model also answers the simulated actuators, so a load reduction that the
governor allows is followed by a temperature that actually falls.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np

REF_LOAD = 0.60
# quantity -> (unit, value at 60 % load, sensor noise sd, resolution, lowest and highest possible reading)
QUANTITIES: dict[str, tuple[str, float, float, float, float, float]] = {
    "engine.load": ("%", 60.0, 0.35, 0.1, 0.0, 115.0),
    "engine.coolant_temp": ("degC", 82.0, 0.20, 0.1, -20.0, 140.0),
    "engine.exhaust_temp": ("degC", 385.0, 1.8, 1.0, -20.0, 750.0),
    "engine.oil_temp": ("degC", 92.0, 0.20, 0.1, -20.0, 160.0),
    "engine.oil_pressure": ("bar", 4.20, 0.025, 0.01, 0.0, 12.0),
    "engine.vibration": ("mm/s", 3.2, 0.10, 0.01, 0.0, 60.0),
    "cooling.raw_water_flow": ("L/min", 185.0, 1.4, 0.5, 0.0, 450.0),
    "space.air_temp": ("degC", 38.0, 0.12, 0.1, -20.0, 120.0),
    "space.smoke_obscuration": ("%/m", 0.20, 0.025, 0.01, 0.0, 30.0),
    "bilge.level": ("cm", 4.0, 0.06, 0.1, 0.0, 120.0),
}
# kind -> (what it acts on, default size, default seconds to develop, the quantities it moves, description)
PROCESS_FAULTS: dict[str, tuple[str, float, float, tuple[str, ...], str]] = {
    "raw_water_blockage": ("engine", 0.65, 6.0, ("cooling.raw_water_flow", "engine.coolant_temp", "engine.exhaust_temp",
                                                 "engine.oil_temp", "engine.oil_pressure"),
                           "Sea-water strainer blocking: raw-water flow falls and the engine runs hot"),
    "oil_leak": ("engine", 0.60, 40.0, ("engine.oil_pressure",), "Lubricating oil being lost: oil pressure falls"),
    "bearing_wear": ("engine", 0.95, 120.0, ("engine.vibration",), "A bearing or coupling working loose: vibration climbs"),
    "overload": ("engine", 1.0, 5.0, ("engine.load",), "Engine pushed to full load"),
    "fire": ("space", 1.0, 25.0, ("space.air_temp", "space.smoke_obscuration"), "Fire in the space: heat and dense smoke"),
    "smoke": ("space", 1.0, 20.0, ("space.air_temp", "space.smoke_obscuration"), "A smouldering source: smoke and a little heat"),
    "flooding": ("space", 0.30, 5.0, ("bilge.level",), "Water coming in: the bilge level rises"),
}
# kind -> (default size, description). Sizes: drift in noise standard deviations per minute, spike in
# standard deviations (one reading in ten), noisy as a multiple of the normal noise.
SENSOR_FAULTS: dict[str, tuple[float, str]] = {
    "stuck": (0.0, "The sensor repeats its last value"),
    "dropout": (0.0, "The sensor sends nothing"),
    "drift": (4.0, "The reading creeps away from the true value"),
    "spike": (30.0, "Occasional wild readings"),
    "noisy": (6.0, "The reading turns noisy"),
}
FAULT_KINDS = tuple(PROCESS_FAULTS) + tuple(SENSOR_FAULTS)
WANDER_S = (180.0, 900.0)       # the load set-point is changed this often when left to itself
WANDER_LOAD = (0.35, 0.90)


def _lag(dt: float, tau: float) -> float:
    return 1.0 - math.exp(-dt / tau) if tau > 0 else 1.0


@dataclass
class Engine:
    name: str
    space: str
    load: float = REF_LOAD
    load_set: float = REF_LOAD
    running: bool = True
    limit: float | None = None      # load ceiling ordered through the actuator port
    flow: float = 185.0
    coolant: float = 82.0
    exhaust: float = 385.0
    oil_temp: float = 92.0
    oil_pressure: float = 4.20
    vibration: float = 3.2
    blockage: float = 0.0           # fraction of the raw-water flow lost
    oil_loss: float = 0.0           # fraction of the oil pressure lost
    wear: float = 0.0               # 0..1
    push: float = 0.0               # 0..1 of the way to full load
    next_change: float = 0.0

    def step(self, dt: float, room: float) -> None:
        target = max(self.load_set, self.push * 1.02) if self.running else 0.0
        if self.limit is not None:
            target = min(target, self.limit)
        self.load += (target - self.load) * _lag(dt, 12.0)
        load, on = self.load, self.running
        flow_clear = 185.0 * (0.70 + 0.50 * load) if on else 0.0      # the pump is driven by the engine
        self.flow += (flow_clear * (1.0 - self.blockage) - self.flow) * _lag(dt, 4.0)
        # Heat to be carried away against what the cooler can carry at this flow.
        heat = 0.25 + 0.75 * load
        capacity = 1.45 * self.flow / 222.0
        excess = max(0.0, heat / max(capacity, 0.05) - 1.0) if on else 0.0
        hot = min(60.0 * excess, 36.0)                                # the coolant boils off before it goes higher
        self.coolant += ((82.0 + 9.0 * (load - REF_LOAD) + hot if on else room) - self.coolant) * _lag(dt, 75.0 if on else 900.0)
        self.exhaust += ((385.0 + 250.0 * (load - REF_LOAD) + 1.6 * hot if on else room + 4.0) - self.exhaust) \
            * _lag(dt, 22.0 if on else 150.0)
        self.oil_temp += ((92.0 + 11.0 * (load - REF_LOAD) + 0.6 * hot if on else room) - self.oil_temp) \
            * _lag(dt, 110.0 if on else 1200.0)
        pressure = (4.20 + 0.80 * (load - REF_LOAD) - 0.015 * (self.oil_temp - 92.0)) * (1.0 - self.oil_loss) if on else 0.0
        self.oil_pressure += (pressure - self.oil_pressure) * _lag(dt, 6.0)
        self.vibration += ((3.2 + 2.0 * (load - REF_LOAD) + 10.0 * self.wear if on else 0.05) - self.vibration) * _lag(dt, 8.0)


@dataclass
class Space:
    name: str
    ambient: float = 30.8
    air_temp: float = 38.0
    smoke: float = 0.20
    bilge: float = 4.0
    heat: float = 0.0               # extra degrees the air is heading for
    smoke_source: float = 0.0       # extra obscuration the air is heading for
    ingress: float = 0.0            # cm of bilge level per second
    pump: bool = False
    ventilation: bool = True

    def step(self, dt: float, mean_load: float) -> None:
        target = self.ambient + 12.0 * mean_load + self.heat + (0.0 if self.ventilation else 3.0)
        self.air_temp += (target - self.air_temp) * _lag(dt, 60.0 if self.heat > 1.0 else 150.0)
        self.smoke += (0.20 + self.smoke_source * (1.0 if self.ventilation else 1.3) - self.smoke) \
            * _lag(dt, 18.0 if self.ventilation or self.smoke_source > 0 else 60.0)
        self.bilge = max(2.0 if self.pump else min(self.bilge, 4.0),
                         self.bilge + (self.ingress - (0.35 if self.pump else 0.0)) * dt)


@dataclass
class Fault:
    id: str
    kind: str
    target: str                     # engine name, space name or sensor id
    magnitude: float
    ramp_s: float
    t0: float
    until: float | None = None
    level: float = 0.0              # 0..1, how far it has developed
    sensors: list[str] = field(default_factory=list)   # the sensors it is expected to move
    hold: float | None = None       # stuck: the value being repeated
    offset: float = 0.0             # drift: accumulated so far


@dataclass
class Channel:
    id: str
    quantity: str
    unit: str
    space: str
    engine: str | None
    noise: float
    resolution: float
    lo: float
    hi: float
    slow: float = 0.0               # slowly wandering part of the sensor error


class EngineRoomSim:
    """Advance with :meth:`step`; it returns one reading per sensor that is still talking."""

    def __init__(self, sensors: list[dict[str, Any]], seed: int = 0, wander: bool = True) -> None:
        self.rng = np.random.default_rng(seed)
        self.seed, self.wander, self.t = seed, wander, 0.0
        self.channels: dict[str, Channel] = {}
        self.engines: dict[str, Engine] = {}
        self.spaces: dict[str, Space] = {}
        self.faults: list[Fault] = []
        self._n = 0
        for spec in sensors:
            quantity = spec.get("quantity")
            if quantity not in QUANTITIES:
                continue
            unit, _, noise, res, lo, hi = QUANTITIES[quantity]
            space = spec["space"]
            self.spaces.setdefault(space, Space(space))
            engine = None
            if quantity.startswith(("engine.", "cooling.")):
                engine = str(spec.get("engine") or "main")
                self.engines.setdefault(engine, Engine(engine, space))
            self.channels[spec["id"]] = Channel(spec["id"], quantity, spec.get("unit") or unit, space, engine,
                                                float(spec.get("noise", noise)), float(spec.get("resolution", res)), lo, hi)
        for e in self.engines.values():
            e.next_change = float(self.rng.uniform(*WANDER_S))

    # ---- the machine ---------------------------------------------------------------------
    def _truth(self, ch: Channel) -> float:
        if ch.engine is not None:
            e = self.engines[ch.engine]
            return {"engine.load": e.load * 100.0, "engine.coolant_temp": e.coolant, "engine.exhaust_temp": e.exhaust,
                    "engine.oil_temp": e.oil_temp, "engine.oil_pressure": e.oil_pressure, "engine.vibration": e.vibration,
                    "cooling.raw_water_flow": e.flow}[ch.quantity]
        s = self.spaces[ch.space]
        return {"space.air_temp": s.air_temp, "space.smoke_obscuration": s.smoke, "bilge.level": s.bilge}[ch.quantity]

    def truth(self, sensor_id: str) -> float:
        """The value with no sensor error (for tests and for scoring)."""
        return self._truth(self.channels[sensor_id])

    def _apply_process_faults(self, dt: float) -> None:
        for e in self.engines.values():
            e.blockage = e.oil_loss = e.wear = e.push = 0.0
        for s in self.spaces.values():
            s.heat = s.smoke_source = s.ingress = 0.0
        for f in self.faults:
            if f.kind not in PROCESS_FAULTS or self.t < f.t0:   # a delayed fault has not started yet
                continue
            f.level = min(1.0, f.level + dt / f.ramp_s) if f.ramp_s > 0 else 1.0
            size = f.magnitude * f.level
            if f.kind == "raw_water_blockage":
                e = self.engines[f.target]
                e.blockage = min(0.98, e.blockage + size)
            elif f.kind == "oil_leak":
                e = self.engines[f.target]
                e.oil_loss = min(0.98, e.oil_loss + size)
            elif f.kind == "bearing_wear":
                self.engines[f.target].wear += size
            elif f.kind == "overload":
                self.engines[f.target].push = max(self.engines[f.target].push, size)
            elif f.kind == "fire":
                s = self.spaces[f.target]
                s.heat, s.smoke_source = s.heat + 45.0 * size, s.smoke_source + 14.0 * size
            elif f.kind == "smoke":
                s = self.spaces[f.target]
                s.heat, s.smoke_source = s.heat + 7.0 * size, s.smoke_source + 6.0 * size
            elif f.kind == "flooding":
                self.spaces[f.target].ingress += size

    def step(self, dt: float) -> dict[str, float]:
        dt = max(1e-3, float(dt))
        self.t += dt
        self._n += 1
        self.faults = [f for f in self.faults if f.until is None or self.t < f.until]
        self._apply_process_faults(dt)
        for e in self.engines.values():
            if self.wander and self.t >= e.next_change:
                e.load_set = float(self.rng.uniform(*WANDER_LOAD))
                e.next_change = self.t + float(self.rng.uniform(*WANDER_S))
            e.step(dt, self.spaces[e.space].air_temp)
        for s in self.spaces.values():
            loads = [e.load for e in self.engines.values() if e.space == s.name]
            s.step(dt, sum(loads) / len(loads) if loads else REF_LOAD)
        sensor_faults: dict[str, list[Fault]] = {}
        for f in self.faults:
            if f.kind in SENSOR_FAULTS and self.t >= f.t0:
                sensor_faults.setdefault(f.target, []).append(f)
        out: dict[str, float] = {}
        keep = _lag(dt, 90.0)
        for ch in self.channels.values():
            ch.slow += -ch.slow * keep + 0.6 * ch.noise * math.sqrt(max(0.0, 1.0 - (1.0 - keep) ** 2)) * float(self.rng.normal())
            noise = ch.noise
            value = self._truth(ch)
            silent = False
            for f in sensor_faults.get(ch.id, ()):
                if f.kind == "dropout":
                    silent = True
                elif f.kind == "noisy":
                    noise *= f.magnitude
                elif f.kind == "drift":
                    f.offset += f.magnitude * ch.noise * dt / 60.0
                    value += f.offset
                elif f.kind == "spike" and self.rng.random() < 0.10:
                    value += f.magnitude * ch.noise * (1.0 if self.rng.random() < 0.5 else -1.0)
            value += ch.slow + noise * float(self.rng.normal())
            value = round(min(ch.hi, max(ch.lo, value)) / ch.resolution) * ch.resolution
            for f in sensor_faults.get(ch.id, ()):
                if f.kind == "stuck":
                    if f.hold is None:
                        f.hold = value
                    value = f.hold
            if not silent:
                out[ch.id] = round(value, 4)
        return out

    # ---- faults ----------------------------------------------------------------------------
    def inject(self, kind: str, target: str | None = None, magnitude: float | None = None, ramp_s: float | None = None,
               duration_s: float | None = None, delay_s: float | None = None) -> dict[str, Any]:
        """Add a fault. ``delay_s`` starts it later (a recorded fire's readings begin when its flames do)."""
        start = self.t + max(0.0, float(delay_s or 0.0))
        if kind in PROCESS_FAULTS:
            on, size, ramp, quantities, _ = PROCESS_FAULTS[kind]
            pool = self.engines if on == "engine" else self.spaces
            if target is None:
                target = next(iter(pool), None)
            if target not in pool:
                raise ValueError(f"no {on} called '{target}' for a {kind} fault")
            sensors = [c.id for c in self.channels.values() if c.quantity in quantities
                       and (c.engine == target if on == "engine" else c.space == target and c.engine is None)]
        elif kind in SENSOR_FAULTS:
            size, ramp = SENSOR_FAULTS[kind][0], 0.0
            if target not in self.channels:
                raise ValueError(f"no sensor called '{target}' for a {kind} fault")
            sensors = [target]
        else:
            raise ValueError(f"unknown fault '{kind}' (known: {', '.join(FAULT_KINDS)})")
        f = Fault(id=f"flt_{self._n}_{len(self.faults)}_{kind}", kind=kind, target=str(target),
                  magnitude=float(size if magnitude is None else magnitude), ramp_s=float(ramp if ramp_s is None else ramp_s),
                  t0=start, until=None if duration_s is None else start + float(duration_s), sensors=sensors)
        self.faults.append(f)
        return self._describe(f)

    def clear(self, fault_id: str | None = None, kind: str | None = None, target: str | None = None) -> int:
        """Remove faults (all of them when called with nothing). Returns how many were removed."""
        before = len(self.faults)
        self.faults = [f for f in self.faults if not ((fault_id is None or f.id == fault_id) and (kind is None or f.kind == kind)
                                                      and (target is None or f.target == target))]
        return before - len(self.faults)

    def _describe(self, f: Fault) -> dict[str, Any]:
        text = PROCESS_FAULTS[f.kind][4] if f.kind in PROCESS_FAULTS else SENSOR_FAULTS[f.kind][1]
        d = asdict(f)
        return {**{k: d[k] for k in ("id", "kind", "target", "magnitude", "ramp_s", "sensors")}, "level": round(f.level, 3),
                "running_s": round(max(0.0, self.t - f.t0), 1), "description": text,
                "family": "process" if f.kind in PROCESS_FAULTS else "sensor"}

    def active(self) -> list[dict[str, Any]]:
        return [self._describe(f) for f in self.faults]

    # ---- orders from the bridge and from the actuator port ---------------------------------------
    def set_load(self, load: float, engine: str | None = None, hold: bool = True) -> None:
        """Set the load (0..1). ``hold`` stops the set-point wandering afterwards."""
        for e in self.engines.values():
            if engine in (None, e.name):
                e.load_set = float(min(1.1, max(0.0, load)))
                if hold:
                    e.next_change = float("inf")

    def settle(self) -> None:
        """Put every channel at its steady value for the present load (start of a run)."""
        hold = self.wander
        self.wander = False
        for e in self.engines.values():
            e.load = e.load_set
        t = self.t
        for _ in range(40):
            self.step(60.0)
        self.t, self.wander = t, hold
        for ch in self.channels.values():
            ch.slow = 0.0

    def restore_normal(self) -> None:
        """End of a demonstration: remove every fault, undo what the simulated actuators did, pump the bilge
        down and put every channel at its steady value, as after a long quiet run. Only a model can do this;
        the telemetry service resets its detectors with it (``TelemetryService.restore_normal``)."""
        self.faults = []
        self.command("reset")
        for s in self.spaces.values():
            s.bilge = min(s.bilge, 4.0)
        self.settle()

    def command(self, action: str, space: str | None = None) -> bool:
        """What the (simulated) actuator does to the (simulated) machine. True if it did anything."""
        engines = [e for e in self.engines.values() if space in (None, e.space)]
        rooms = [s for s in self.spaces.values() if space in (None, s.name)]
        if action == "reduce_engine_load":
            for e in engines:
                e.limit = 0.25
            return bool(engines)
        if action in ("shutdown_engine", "close_fuel_valve"):
            for e in engines:
                e.running = False
            return bool(engines)
        if action == "start_bilge_pump":
            for s in rooms:
                s.pump = True
            return bool(rooms)
        if action == "stop_ventilation":
            for s in rooms:
                s.ventilation = False
            return bool(rooms)
        if action == "reset":
            for e in engines:
                e.limit, e.running = None, True
            for s in rooms:
                s.pump, s.ventilation = False, True
            return True
        return False

    def state(self) -> dict[str, Any]:
        return {"t": round(self.t, 1), "seed": self.seed,
                "engines": [{"name": e.name, "space": e.space, "running": e.running, "load": round(e.load * 100, 1),
                             "load_set": round(e.load_set * 100, 1), "limit": None if e.limit is None else round(e.limit * 100)}
                            for e in self.engines.values()],
                "spaces": [{"name": s.name, "bilge_pump": s.pump, "ventilation": s.ventilation} for s in self.spaces.values()],
                "faults": self.active()}
