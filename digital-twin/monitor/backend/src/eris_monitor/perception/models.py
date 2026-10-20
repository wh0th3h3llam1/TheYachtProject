"""Loads the models the perception service runs, as named by ``models/registry.json``.

The registry has one *active* entry per slot (detector, person, verifier). A model that is
missing simply is not used: the rule detectors always run, so the service starts and raises
alarms on a machine that has no trained weights at all.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger("eris_monitor.perception")

DEFAULT_PROVIDERS = ["CPUExecutionProvider"]


@dataclass
class ModelSet:
    yolo: Any = None
    person: Any = None
    verifier: Any = None

    def info(self) -> dict[str, Any]:
        return {"detector": self.yolo.info() if self.yolo is not None else None,
                "person": self.person.info() if self.person is not None else None,
                "verifier": {"version": self.verifier.version, "name": self.verifier.name, **(self.verifier.info or {})}
                if self.verifier is not None else None}


def read_registry(models_dir: Path) -> dict[str, Any]:
    path = Path(models_dir) / "registry.json"
    if not path.exists():
        return {"models": [], "active": {}, "history": []}
    reg = json.loads(path.read_text(encoding="utf-8"))
    reg.setdefault("models", [])
    reg.setdefault("active", {})
    reg.setdefault("history", [])
    return reg


def _entry(reg: dict[str, Any], name: str | None) -> dict[str, Any] | None:
    return next((m for m in reg["models"] if m.get("name") == name), None) if name else None


