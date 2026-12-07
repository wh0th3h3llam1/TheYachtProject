"""What is normal for a reading, and how far the present one is from it.

A fixed alarm limit says "the coolant is too hot". It cannot say "the coolant is five degrees
hotter than it should be at this load", which is true several minutes earlier. The detectors
here answer the second question.

* :class:`Expected` predicts each reading from the engine load, seen through a few first-order
  lags (:class:`LoadLags`), with recursive least squares. The prediction comes with a spread
  that widens in conditions the model has not met, so a load it has never seen is "uncertain",
  not "abnormal". The model learns only from readings close to its prediction, so a developing
  fault is not absorbed into "normal"; after ``hold_max_s`` it accepts the new level, so a
  permanent change does not alarm for ever.
* :class:`ChannelMonitor` turns the difference into a z-score, accumulates small persistent
  shifts (two-sided CUSUM), fits the recent trend to say when a limit will be reached, and
  notices a sensor that has stopped changing.
* :class:`JointDetector` looks at all readings of one machine together (Hotelling's T-squared,
  or an isolation forest), for the case where no single reading is far out but the combination
  is one that never occurs in normal running.

Limits for the z-score and the CUSUM are checked against a commissioning run and widened if
normal operation ever came close to them (:meth:`ChannelMonitor.calibrate`).
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, fields
from typing import Any

import numpy as np

from .simulator import QUANTITIES


@dataclass
class DetectorConfig:
    load_lags_s: tuple[float, ...] = (0.0, 20.0, 90.0, 300.0)
    warmup_samples: int = 60
    learn_below_z: float = 3.0
    hold_max_s: float = 1800.0
    forget_samples: float = 20000.0
    stop_below_load: float = 5.0
    z: float = 6.0
    confirm_samples: int = 3
    cusum_slack: float = 1.5
    cusum_limit: float = 30.0
    calibrate_margin: float = 1.3
    clear_z: float = 2.5
    clear_s: float = 30.0
    cooldown_s: float = 120.0
    joint: str = "hotelling"
    joint_quantile: float = 0.9995
    joint_margin: float = 1.5
    joint_confirm_samples: int = 5
    use_load: bool = True           # ablation: False compares each reading with its own running mean

    @classmethod
    def from_policy(cls, policy: dict[str, Any], **overrides: Any) -> "DetectorConfig":
        known = {f.name for f in fields(cls)}
        values = {**(policy.get("expected") or {}), **(policy.get("anomaly") or {}), **overrides}
        values = {k: v for k, v in values.items() if k in known}
        if "load_lags_s" in values:
            values["load_lags_s"] = tuple(float(x) for x in values["load_lags_s"])
        return cls(**values)


def _lag(dt: float, tau: float) -> float:
    return 1.0 - math.exp(-dt / tau) if tau > 0 else 1.0


class LoadLags:
    """The load as the regressors of the expected-value model: a constant, and the load seen
    through each lag, measured from the first load met."""

    def __init__(self, taus: tuple[float, ...], use_load: bool = True) -> None:
        self.taus = tuple(taus) if use_load else ()
        self.ref: float | None = None
        self.state = np.zeros(len(self.taus))
        self.phi = np.concatenate(([1.0], self.state))

    @property
    def n(self) -> int:
        return 1 + len(self.taus)

    def update(self, load_pct: float | None, dt: float) -> np.ndarray:
        if load_pct is not None and self.taus:
            x = float(load_pct) / 100.0
            if self.ref is None:
                self.ref = x
                self.state[:] = x
            else:
                for i, tau in enumerate(self.taus):
                    self.state[i] += (x - self.state[i]) * _lag(dt, tau)
            self.phi = np.concatenate(([1.0], self.state - self.ref))
        return self.phi

    def settle(self, load_pct: float) -> None:
        """Every lag at the present load, as after a long steady run (used when the engine model is reset)."""
        if self.taus and self.ref is not None:
            self.state[:] = float(load_pct) / 100.0
            self.phi = np.concatenate(([1.0], self.state - self.ref))


class Expected:
    """Recursive least squares with a forgetting factor and a running estimate of the noise."""

    P0 = 1.0e4

    def __init__(self, n: int, noise: float, forget_samples: float) -> None:
        self.theta = np.zeros(n)
        self.P = np.eye(n) * self.P0
        self.lam = 1.0 - 1.0 / max(100.0, forget_samples)
        self.floor = max(noise, 1e-9) ** 2 * 0.25
        self.var = max(noise, 1e-9) ** 2 * 2.25
        self.n = 0

    def predict(self, phi: np.ndarray) -> tuple[float, float, float]:
        """Expected value, the spread of a reading around it, and the leverage of this condition."""
        leverage = float(phi @ self.P @ phi)
        return float(phi @ self.theta), math.sqrt(self.var * (1.0 + leverage)), leverage

    def learn(self, phi: np.ndarray, y: float) -> None:
        if self.n == 0:
            self.theta[0] = y               # start at the first reading, not at zero
        p_phi = self.P @ phi
        leverage = float(phi @ p_phi)
        err = y - float(phi @ self.theta)
        gain = p_phi / (self.lam + leverage)
        self.theta += gain * err
        self.P = (self.P - np.outer(gain, p_phi)) / self.lam
        trace = float(np.trace(self.P))
        if trace > self.P0 * len(self.theta):   # forgetting must not blow up what is not being excited
            self.P *= self.P0 * len(self.theta) / trace
        self.n += 1
        if self.n > 1:
            self.var += (err * err / (1.0 + leverage) - self.var) / min(self.n, 2000)
            self.var = max(self.var, self.floor)

    def reseat(self) -> None:
        """Accept that normal has moved: keep the coefficients, forget how sure we were."""
        self.P = np.eye(len(self.theta)) * self.P0


@dataclass
class Reading:
    """One reading with everything the detectors make of it."""

    sensor_id: str
    ts: float
    value: float
    expected: float | None = None
    sigma: float | None = None
    z: float = 0.0
    cusum: float = 0.0              # the larger side, signed: positive means high
    slope_per_min: float = 0.0
    eta_s: float | None = None      # seconds until the alarm limit at the present rate
    beyond: str | None = None       # "above" | "below" the alarm limit
    cleared: bool = True            # comfortably back inside the limit
    unusual: bool = False           # z-score rule, this reading
    drifting: bool = False          # CUSUM rule
    stuck_s: float = 0.0
    stuck: bool = False
    implausible: bool = False
    idle: bool = False              # the engine is stopped: nothing is judged
    warming: bool = False

    def state(self) -> str:
        if self.implausible or self.stuck:
            return "fault"
        if self.idle:
            return "idle"
        if self.beyond:
            return "alarm"
        if self.unusual or self.drifting:
            return "unusual"
        return "starting" if self.warming else "ok"


class ChannelMonitor:
    def __init__(self, spec: dict[str, Any], cfg: DetectorConfig, n_features: int, limits: dict[str, Any] | None = None,
                 deadband: float = 0.03, stuck_s: float = 45.0, stuck_factor: float = 5.0) -> None:
        self.id, self.quantity = spec["id"], spec.get("quantity") or ""
        self.name = spec.get("name") or spec["id"]
        self.cfg = cfg
        known = QUANTITIES.get(self.quantity)
        self.unit = spec.get("unit") or (known[0] if known else "")
        noise = float(spec.get("noise") or (known[2] if known else 0.0) or 0.0)
        self.resolution = float(spec.get("resolution") or (known[3] if known else 0.0) or 0.0)
        self.range = (known[4], known[5]) if known else (-math.inf, math.inf)
        self.model = Expected(n_features, max(noise, self.resolution / math.sqrt(12.0), 1e-6), cfg.forget_samples)
        limits = limits or {}
        self.above = spec.get("warn_above", limits.get("above"))
        self.below = spec.get("warn_below", limits.get("below"))
        self.hazard = limits.get("hazard")
        self.deadband = deadband
        self.z_limit, self.cusum_limit = cfg.z, cfg.cusum_limit
        self.cusum_hi = self.cusum_lo = 0.0
        self.abnormal_since: float | None = None
        self.stuck_s, self.stuck_factor = stuck_s, stuck_factor
        self.run_value: float | None = None
        self.run_since = 0.0
        self.max_run_s = 0.0            # longest unchanged stretch seen while healthy
        self.recent: deque[tuple[float, float]] = deque(maxlen=30)
        self.recording = False          # commissioning: remember how far normal operation went
        self.seen_z = self.seen_cusum = 0.0
        self.last: Reading | None = None

    # ---- one reading -------------------------------------------------------------------------
    def update(self, value: float, phi: np.ndarray, ts: float, idle: bool = False) -> Reading:
        cfg, m = self.cfg, self.model
        r = Reading(self.id, ts, float(value), idle=idle)
        r.implausible = not (self.range[0] - 1e-9 <= value <= self.range[1] + 1e-9)
        if self.run_value is None or value != self.run_value:
            if self.recording and self.run_value is not None:
                self.max_run_s = max(self.max_run_s, ts - self.run_since)
            self.run_value, self.run_since = value, ts
        r.stuck_s = ts - self.run_since
        r.stuck = (not idle) and r.stuck_s >= max(self.stuck_s, self.stuck_factor * self.max_run_s) > 0
        if idle or r.implausible:
            # A stopped engine is not judged, and an impossible value teaches the model nothing.
            self.cusum_hi = self.cusum_lo = 0.0
            self.recent.clear()
            self.last = r
            return r
        r.warming = m.n < cfg.warmup_samples
        if m.n == 0:
            m.learn(phi, value)
            r.expected, r.sigma = value, math.sqrt(m.var)
            self.last = r
            return r
        mean, sd, _ = m.predict(phi)
        r.expected, r.sigma = mean, sd
        r.z = (value - mean) / sd
        if r.warming or abs(r.z) < cfg.learn_below_z:
            m.learn(phi, value)
            self.abnormal_since = None
        elif self.abnormal_since is None:
            self.abnormal_since = ts
        elif ts - self.abnormal_since >= cfg.hold_max_s:
            m.reseat()
            m.learn(phi, value)
            self.abnormal_since = None
            self.cusum_hi = self.cusum_lo = 0.0
        if not r.warming:
            cap = 4.0 * self.cusum_limit
            self.cusum_hi = min(cap, max(0.0, self.cusum_hi + r.z - cfg.cusum_slack))
            self.cusum_lo = min(cap, max(0.0, self.cusum_lo - r.z - cfg.cusum_slack))
            if self.recording:
                self.seen_z = max(self.seen_z, abs(r.z))
                self.seen_cusum = max(self.seen_cusum, self.cusum_hi, self.cusum_lo)
            r.cusum = self.cusum_hi if self.cusum_hi >= self.cusum_lo else -self.cusum_lo
            r.unusual = abs(r.z) >= self.z_limit
            r.drifting = max(self.cusum_hi, self.cusum_lo) >= self.cusum_limit
        if self.above is not None:
            if value >= self.above:
                r.beyond = "above"
            r.cleared = value < self.above - self.deadband * abs(self.above)
        if self.below is not None:
            if value <= self.below:
                r.beyond = "below"
            r.cleared = r.cleared and value > self.below + self.deadband * abs(self.below)
        self.recent.append((ts, float(value)))
        self._trend(r)
        self.last = r
        return r

    def _trend(self, r: Reading) -> None:
        """Slope of the last half minute, and how long until the limit if it keeps going."""
        if len(self.recent) < 10:
            return
        t = np.array([p[0] for p in self.recent]) - self.recent[-1][0]
        y = np.array([p[1] for p in self.recent])
        tm, ym = t.mean(), y.mean()
        sxx = float(((t - tm) ** 2).sum())
        if sxx <= 0:
            return
        slope = float(((t - tm) * (y - ym)).sum()) / sxx
        resid = y - (ym + slope * (t - tm))
        se = math.sqrt(float((resid ** 2).sum()) / max(1, len(y) - 2) / sxx)
        if abs(slope) < 4.0 * max(se, 1e-12):
            return                          # not distinguishable from flat
        r.slope_per_min = slope * 60.0
        for limit, sign in ((self.above, 1.0), (self.below, -1.0)):
            if limit is not None and slope * sign > 0 and (limit - r.value) * sign > 0:
                eta = (limit - r.value) / slope
                if 0 < eta < 3600:
                    r.eta_s = eta

    # ---- commissioning -----------------------------------------------------------------------
    def calibrate(self) -> None:
        """Never run tighter than normal operation was seen to go, with a margin."""
        margin = self.cfg.calibrate_margin
        self.z_limit = max(self.cfg.z, margin * self.seen_z)
        self.cusum_limit = max(self.cfg.cusum_limit, margin * self.seen_cusum)
        self.recording = False
        self.cusum_hi = self.cusum_lo = 0.0
        self.abnormal_since = None
        self.recent.clear()
        self.run_value = None

    def snapshot(self) -> tuple:
        """What the expected-value model has learned so far (a copy)."""
        m = self.model
        return (m.theta.copy(), m.P.copy(), m.var, m.n)

    def restore(self, snap: tuple | None = None) -> None:
        """Start the short-term state afresh and, when a snapshot is given, put the expected-value model back to
        it. Used when the machine is known to have been put back to normal (the demo reset): a fault that develops
        slowly is partly learned as it grows, because readings within ``learn_below_z`` teach the model, and with
        that model the normal readings after the reset would look unusual the other way."""
        if snap is not None:
            m = self.model
            m.theta, m.P, m.var, m.n = snap[0].copy(), snap[1].copy(), snap[2], snap[3]
        self.reset_runtime()

    def reset_runtime(self) -> None:
        self.cusum_hi = self.cusum_lo = 0.0
        self.abnormal_since = None
        self.recent.clear()
        self.run_value = None

    def info(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "quantity": self.quantity, "unit": self.unit, "above": self.above,
                "below": self.below, "hazard": self.hazard, "z_limit": round(self.z_limit, 2),
                "cusum_limit": round(self.cusum_limit, 1), "samples": self.model.n, "noise": round(math.sqrt(self.model.var), 5),
                "max_unchanged_s": round(self.max_run_s, 1)}


class JointDetector:
    """All readings of one machine taken together.

    ``hotelling``: the z-scores of the group, weighted by how they move together in normal
    running (T-squared). ``isolation_forest``: an isolation forest fitted to the same vectors.
    Either way the alarm level comes from the commissioning run, not from a textbook table,
    because the z-scores of a real machine are neither independent nor exactly normal.
    """

    def __init__(self, ids: list[str], kind: str = "hotelling", quantile: float = 0.9995, margin: float = 1.5,
                 seed: int = 0) -> None:
        self.ids, self.kind, self.quantile, self.margin, self.seed = list(ids), kind, quantile, margin, seed
        self.rows: list[list[float]] = []
        self.threshold: float | None = None
        self.inv: np.ndarray | None = None
        self.forest = None
        self.median = 0.0

    @property
    def ready(self) -> bool:
        return self.threshold is not None

    def collect(self, z: dict[str, float]) -> None:
        if all(i in z for i in self.ids):
            self.rows.append([z[i] for i in self.ids])

    def fit(self) -> bool:
        if self.kind == "none" or len(self.ids) < 2 or len(self.rows) < 50 * len(self.ids):
            return False
        data = np.asarray(self.rows, dtype=float)
        if self.kind == "isolation_forest":
            from sklearn.ensemble import IsolationForest

            self.forest = IsolationForest(n_estimators=100, max_samples=min(256, len(data)), random_state=self.seed)
            self.forest.fit(data)
            scores = -self.forest.score_samples(data)
            self.median = float(np.median(scores))
            top = float(np.quantile(scores, self.quantile))
            self.threshold = top + (self.margin - 1.0) * (top - self.median)
        else:
            cov = np.cov(data, rowvar=False)
            cov = 0.9 * cov + 0.1 * np.diag(np.diag(cov)) + 1e-6 * np.eye(len(self.ids))   # shrink towards independence
            self.inv = np.linalg.inv(cov)
            scores = np.einsum("ij,jk,ik->i", data, self.inv, data)
            self.threshold = self.margin * float(np.quantile(scores, self.quantile))
        self.rows = []
        return True

    def score(self, z: dict[str, float]) -> tuple[float, dict[str, float]] | None:
        """(score, contribution of each reading), or None when a reading is missing."""
        if not self.ready or not all(i in z for i in self.ids):
            return None
        v = np.array([z[i] for i in self.ids], dtype=float)
        if self.forest is not None:
            return float(-self.forest.score_samples(v[None, :])[0]), {i: abs(float(x)) for i, x in zip(self.ids, v)}
        w = self.inv @ v
        return float(v @ w), {i: float(a * b) for i, a, b in zip(self.ids, v, w)}

    def score_many(self, data: np.ndarray) -> np.ndarray:
        if self.forest is not None:
            return -self.forest.score_samples(data)
        return np.einsum("ij,jk,ik->i", data, self.inv, data)
