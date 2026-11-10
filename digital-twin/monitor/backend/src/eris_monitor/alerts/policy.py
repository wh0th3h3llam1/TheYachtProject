"""Alarm policy helpers: severity from confidence, and the template text for an alert."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

DEFAULT = Path(__file__).resolve().parent / "policy.yaml"
ORDER = ("low", "medium", "high", "critical")
HAZARD_NAMES = {"fire": "fire", "smoke": "smoke", "leak": "a leak", "overheating": "overheating",
                "abnormal_motion": "unusual movement", "camera_loss": "camera feed lost",
                "camera_frozen": "frozen camera picture", "camera_dark": "dark camera picture",
                "low_oil_pressure": "low oil pressure", "sensor_fault": "a sensor fault",
                "telemetry_anomaly": "an unusual reading", "security": "an evidence check failure"}


def load_alarm_policy(path: str | Path | None = None) -> dict[str, Any]:
    with open(path or DEFAULT, encoding="utf-8") as f:
        return yaml.safe_load(f)


def severity_for(hazard: str, confidence: float, policy: dict[str, Any]) -> str:
    sev = policy["severity"]
    fixed = (sev.get("fixed") or {}).get(hazard)
    if fixed:
        return fixed
    level = "critical"
    for upper, name in sev["bands"]:
        if confidence < float(upper):
            level = name
            break
    for at_least, floor in (sev.get("floors") or {}).get(hazard, []):
        if confidence >= float(at_least) and ORDER.index(floor) > ORDER.index(level):
            level = floor
    cap = (sev.get("caps") or {}).get(hazard)          # e.g. a loose object is never ALARM priority
    if cap and ORDER.index(level) > ORDER.index(cap):
        level = cap
    return level


class _Safe(dict):
    def __missing__(self, key: str) -> str:
        return ""


def render_template(hazard: str, policy: dict[str, Any], **values: Any) -> dict[str, Any]:
    """Title, explanation and first actions for a hazard, with no model involved."""
    t = (policy.get("templates") or {}).get(hazard) or policy["templates"]["default"]
    ts = values.pop("start_ts", None)
    v = _Safe(values)
    v.setdefault("hazard_name", HAZARD_NAMES.get(hazard, hazard.replace("_", " ")))
    if ts is not None:
        v["time"] = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%H:%M:%S UTC")
    if isinstance(v.get("confidence"), (int, float)):
        v["confidence"] = f"{float(v['confidence']):.2f}"
    title = t["title"].format_map(v)
    title = title[:1].upper() + title[1:]
    return {"title": title, "explanation": " ".join(t["explanation"].format_map(v).split()),
            "actions": list(t.get("actions") or [])}
