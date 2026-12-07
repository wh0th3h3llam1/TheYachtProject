"""Small shared helpers: ids, canonical JSON, hashes and UTC time formatting."""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def new_id(prefix: str) -> str:
    """Unique id with a readable type prefix, for example ``evt_3f9c...``."""
    return f"{prefix}_{uuid.uuid4().hex[:20]}"


def canonical_json(obj: Any) -> bytes:
    """Deterministic JSON used for signatures and hashes: sorted keys, no spaces, UTF-8."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def iso(ts: float | None) -> str | None:
    """Epoch seconds to an ISO 8601 UTC string with a trailing Z (never a naive timestamp)."""
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_ts(value: float | int | str | datetime) -> float:
    """Accept epoch seconds, an ISO 8601 string or a datetime; naive values are read as UTC."""
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, datetime):
        dt = value
    else:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def r3(x: float) -> float:
    """Round to milliseconds / three decimals so signed floats have one stable text form."""
    return round(float(x), 3)


def r4(x: float) -> float:
    return round(float(x), 4)
