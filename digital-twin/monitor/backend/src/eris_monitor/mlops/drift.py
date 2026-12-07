"""Input drift monitoring: is the data the models see now distributed like the data they saw at start-up?

Two kinds of channel, both fed from the bus:

* ``camera:<id>``: detector confidence scores, one value per detection statement in each
  ``perception/<camera>/detections`` frame message. Frames with no detection add nothing, so on a quiet camera
  this channel fills slowly; it measures the score distribution of what the detector does report.
* ``residual:<sensor>``: telemetry residual ``value - baseline`` from each ``telemetry/<sensor>`` sample. The
  baseline is what the engine-load model expects at the present load; samples without one (warming up, engine
  idle) are skipped.

For each channel the first ``ref_size`` values after start-up are frozen as the reference window. The telemetry
service commissions its models before it publishes anything, so the telemetry reference is the first minutes of
normal running after commissioning. After that, the last ``window`` values form the rolling current window.
:meth:`DriftMonitor.report` compares the two with the Population Stability Index (10 bins on the reference
deciles) and the two-sample Kolmogorov-Smirnov statistic. PSI below 0.1 is ``ok``, 0.1 to 0.25 ``watch``, 0.25
or more ``drift``. A channel reports ``collecting`` until it has ``min_current`` current values.

Sample size matters: two samples of one distribution still give a PSI of about ``(bins - 1) * (1/n_ref + 1/n_cur)``
from noise alone (about 0.04 at 500/500, which crosses 0.1 now and then). The defaults (2000 reference values, a
1000-value window) keep that noise floor near 0.013. At one telemetry sample per second the reference is the
first 33 minutes after start-up.

Per message the cost is a dictionary lookup and an append; the statistics are computed only when asked.
Drift here means the input changed (lighting, lens dirt, a new engine condition, a sensor going off-calibration);
it is a prompt to look and perhaps recalibrate, not an alarm.
"""
from __future__ import annotations

import threading
from collections import deque
from typing import Any

import numpy as np

WATCH = 0.1
DRIFT = 0.25
_ORDER = {"collecting": 0, "ok": 1, "watch": 2, "drift": 3}


def psi(reference, current, bins: int = 10, eps: float = 1e-4) -> float:
    """Population Stability Index of ``current`` against ``reference``.

    Bin edges are the reference quantiles, so each reference bin holds about the same share; repeated edges
    (many identical reference values) are merged. Empty bins are floored at ``eps`` to keep the log finite."""
    ref = np.asarray(reference, dtype=float)
    cur = np.asarray(current, dtype=float)
    if ref.size == 0 or cur.size == 0:
        return float("nan")
    edges = np.unique(np.quantile(ref, np.linspace(0.0, 1.0, bins + 1)[1:-1]))
    # Bins are (-inf, e1], (e1, e2], ..., (ek, inf): a value equal to an edge goes to the lower bin, so a reference
    # that is mostly one value (say 0.0) still gets that value a bin of its own.
    r = np.bincount(np.searchsorted(edges, ref, side="left"), minlength=edges.size + 1) / ref.size
    c = np.bincount(np.searchsorted(edges, cur, side="left"), minlength=edges.size + 1) / cur.size
    r, c = np.clip(r, eps, None), np.clip(c, eps, None)
    return float(np.sum((c - r) * np.log(c / r)))


def ks_statistic(reference, current) -> float:
    """Two-sample Kolmogorov-Smirnov statistic: the largest gap between the two empirical CDFs (0 to 1)."""
    a = np.sort(np.asarray(reference, dtype=float))
    b = np.sort(np.asarray(current, dtype=float))
    if a.size == 0 or b.size == 0:
        return float("nan")
    grid = np.concatenate([a, b])
    fa = np.searchsorted(a, grid, side="right") / a.size
    fb = np.searchsorted(b, grid, side="right") / b.size
    return float(np.max(np.abs(fa - fb)))


def level(value: float) -> str:
    if value != value:  # NaN
        return "collecting"
    return "drift" if value >= DRIFT else "watch" if value >= WATCH else "ok"


class _Channel:
    __slots__ = ("reference", "current", "seen", "ref_size")

    def __init__(self, ref_size: int, window: int) -> None:
        self.ref_size = ref_size
        self.reference: list[float] = []
        self.current: deque[float] = deque(maxlen=window)
        self.seen = 0

    def add(self, x: float) -> None:
        self.seen += 1
        if len(self.reference) < self.ref_size:
            self.reference.append(x)
        else:
            self.current.append(x)


class DriftMonitor:
    def __init__(self, bus=None, ref_size: int = 2000, window: int = 1000, min_current: int = 200,
                 bins: int = 10) -> None:
        self.bus = bus
        self.ref_size, self.window, self.min_current, self.bins = ref_size, window, min_current, bins
        self._channels: dict[str, _Channel] = {}
        self._lock = threading.Lock()

    def start(self) -> "DriftMonitor":
        if self.bus is not None:
            self.bus.subscribe("perception/+/detections", self._on_detections, "drift.detections")
            self.bus.subscribe("telemetry/+", self._on_sample, "drift.telemetry")
        return self

    # ---- feeding --------------------------------------------------------------------------------
    def observe(self, key: str, value: float) -> None:
        with self._lock:
            ch = self._channels.get(key)
            if ch is None:
                ch = self._channels[key] = _Channel(self.ref_size, self.window)
            ch.add(float(value))

    def _on_detections(self, topic: str, msg: dict[str, Any]) -> None:
        camera = msg.get("camera") or topic.split("/")[1]
        for st in msg.get("statements") or ():
            conf = st.get("confidence")
            if conf is not None:
                self.observe(f"camera:{camera}", conf)

    def _on_sample(self, topic: str, msg: dict[str, Any]) -> None:
        value, baseline = msg.get("value"), msg.get("baseline")
        if value is None or baseline is None:
            return
        self.observe(f"residual:{msg.get('sensor_id') or topic.split('/')[1]}", float(value) - float(baseline))

    def recapture(self, key: str | None = None) -> None:
        """Forget the reference (of one channel, or all) so that the next values become the new reference,
        for instance after recommissioning or recalibrating a camera."""
        with self._lock:
            for k in [key] if key else list(self._channels):
                self._channels.pop(k, None)

    # ---- reporting ------------------------------------------------------------------------------
    def channel(self, key: str) -> dict[str, Any]:
        with self._lock:
            ch = self._channels.get(key)
            if ch is None:
                return {"key": key, "status": "collecting", "n_reference": 0, "n_current": 0, "psi": None, "ks": None}
            ref, cur = list(ch.reference), list(ch.current)
        kind, _, name = key.partition(":")
        out: dict[str, Any] = {"key": key, "kind": kind, "name": name, "n_reference": len(ref), "n_current": len(cur),
                               "psi": None, "ks": None, "status": "collecting"}
        if len(ref) >= self.ref_size and len(cur) >= self.min_current:
            p, k = psi(ref, cur, self.bins), ks_statistic(ref, cur)
            out.update(psi=round(p, 4), ks=round(k, 4), status=level(p),
                       reference_mean=round(float(np.mean(ref)), 4), current_mean=round(float(np.mean(cur)), 4))
        return out

    def report(self) -> dict[str, Any]:
        with self._lock:
            keys = sorted(self._channels)
        channels = [self.channel(k) for k in keys]
        worst = max((c["status"] for c in channels), key=_ORDER.__getitem__, default="collecting")
        return {"status": worst, "thresholds": {"watch": WATCH, "drift": DRIFT},
                "reference_size": self.ref_size, "window": self.window, "min_current": self.min_current,
                "channels": channels}

    def summary(self) -> dict[str, Any]:
        """Short form for the health output: the worst status and which channels are at watch or drift."""
        rep = self.report()
        return {"status": rep["status"],
                "drift": [c["key"] for c in rep["channels"] if c["status"] == "drift"],
                "watch": [c["key"] for c in rep["channels"] if c["status"] == "watch"]}
