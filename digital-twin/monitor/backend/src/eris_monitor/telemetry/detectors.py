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


