"""Load and validate the governor policy file."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from .engine import validate_policy

DEFAULT_POLICY = Path(__file__).resolve().parent / "policy.yaml"


def load_policy(path: str | Path | None = None) -> dict[str, Any]:
    with open(path or DEFAULT_POLICY, encoding="utf-8") as f:
        return validate_policy(yaml.safe_load(f))
