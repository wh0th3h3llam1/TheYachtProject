"""Vessel description, sensor registry and operators.

``config/vessel.yaml`` lists the spaces, cameras and telemetry sensors on board. Provisioning
creates one key pair per physical sensor, writes the public half to the ``sensor`` table and
adds a ``sensor`` node to the provenance graph. The governor only ever sees public keys.
"""
from __future__ import annotations

import hashlib
import hmac
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select

from .db import Database
from .db.models import Operator, Sensor
from .signing import KeyStore

PBKDF2_ROUNDS = 120_000


@dataclass
class Vessel:
    name: str = "Demo vessel"
    spaces: list[dict[str, Any]] = field(default_factory=list)
    cameras: list[dict[str, Any]] = field(default_factory=list)
    sensors: list[dict[str, Any]] = field(default_factory=list)
    operators: list[dict[str, Any]] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)

    def space_name(self, space_id: str) -> str:
        for s in self.spaces:
            if s["id"] == space_id:
                return s.get("name", space_id)
        return space_id.replace("_", " ")

    def camera(self, camera_id: str) -> dict[str, Any] | None:
        return next((c for c in self.cameras if c["id"] == camera_id), None)

    def sensor(self, sensor_id: str) -> dict[str, Any] | None:
        return next((s for s in self.sensors if s["id"] == sensor_id), None)


def load_vessel(path: str | Path) -> Vessel:
    path = Path(path)
    if not path.exists():
        return Vessel()
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    v = Vessel(name=(raw.get("vessel") or {}).get("name", "Demo vessel"), spaces=raw.get("spaces") or [],
               cameras=raw.get("cameras") or [], sensors=raw.get("sensors") or [],
               operators=raw.get("operators") or [], raw=raw)
    problems = validate_vessel(v)
    if problems:
        raise ValueError(f"{path.name} is not valid:\n  - " + "\n  - ".join(problems))
    return v


def validate_vessel(v: Vessel) -> list[str]:
    """Catch configuration mistakes at start-up instead of as a silent camera or sensor fault."""
    out: list[str] = []
    spaces = [s.get("id") for s in v.spaces]
    if len(set(spaces)) != len(spaces):
        out.append("space ids must be unique")
    ids: list[str] = []
    for kind, items in (("camera", v.cameras), ("sensor", v.sensors), ("operator", v.operators)):
        for it in items:
            if not it.get("id"):
                out.append(f"a {kind} has no id")
                continue
            ids.append(f"{kind}:{it['id']}")
            if kind != "operator" and it.get("space") not in spaces:
                out.append(f"{kind} {it['id']} is in unknown space {it.get('space')!r}")
    for c in v.cameras:
        src = c.get("source") or {}
        if src.get("type") == "file" and not src.get("path"):
            out.append(f"camera {c.get('id')} plays a file but gives no path")
    for o in v.operators:
        if not str(o.get("pin") or "").isdigit() or len(str(o.get("pin"))) < 4:
            out.append(f"operator {o.get('id')} needs a PIN of at least 4 digits")
    if len(set(ids)) != len(ids):
        out.append("camera, sensor and operator ids must be unique")
    return out


def hash_pin(pin: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), bytes.fromhex(salt), PBKDF2_ROUNDS).hex()


class Registry:
    """Read and maintain the sensor registry and the operator list."""

    def __init__(self, db: Database, keys: KeyStore, clock) -> None:
        self.db, self.keys, self.clock = db, keys, clock
        self._cache: dict[str, dict[str, Any]] | None = None

    # ---- sensors ---------------------------------------------------------------
    def register_sensor(self, sensor_id: str, *, name: str, sensor_type: str, space: str, physical_id: str | None = None,
                        quantity: str | None = None, unit: str | None = None, meta: dict | None = None,
                        public_key: str | None = None) -> dict[str, Any]:
        """Create or update a sensor. Without ``public_key`` the key is created and held locally."""
        pub = public_key or self.keys.get(sensor_id).public_b64
        from .signing import key_id_of

        now = self.clock.now()
        with self.db.write() as s:
            row = s.get(Sensor, sensor_id)
            if row is None:
                row = Sensor(id=sensor_id, created_ts=now, status="active", name=name, physical_id=physical_id or sensor_id,
                             sensor_type=sensor_type, space=space, public_key=pub, key_id=key_id_of(pub), updated_ts=now)
                s.add(row)
            row.name, row.sensor_type, row.space = name, sensor_type, space
            row.physical_id = physical_id or sensor_id
            row.quantity, row.unit, row.meta = quantity, unit, meta or {}
            row.public_key, row.key_id, row.updated_ts = pub, key_id_of(pub), now
        self._cache = None
        return self.snapshot()[sensor_id]

    def set_status(self, sensor_id: str, status: str) -> None:
        with self.db.write() as s:
            row = s.get(Sensor, sensor_id)
            if row is None:
                raise KeyError(sensor_id)
            row.status, row.updated_ts = status, self.clock.now()
        self._cache = None

    def snapshot(self) -> dict[str, dict[str, Any]]:
        """sensor_id -> public facts. This is the registry the governor checks statements against."""
        if self._cache is None:
            with self.db.read() as s:
                self._cache = {r.id: {"id": r.id, "name": r.name, "physical_id": r.physical_id, "sensor_type": r.sensor_type,
                                      "space": r.space, "quantity": r.quantity, "unit": r.unit, "public_key": r.public_key,
                                      "key_id": r.key_id, "status": r.status, "meta": r.meta or {}}
                               for r in s.scalars(select(Sensor))}
        return self._cache

    def invalidate(self) -> None:
        self._cache = None

    # ---- operators -------------------------------------------------------------
    def set_operator(self, op_id: str, name: str, role: str, pin: str) -> None:
        salt = os.urandom(16).hex()
        with self.db.write() as s:
            row = s.get(Operator, op_id)
            if row is None:
                row = Operator(id=op_id, name=name, role=role, salt=salt, pin_hash=hash_pin(pin, salt), active=1)
                s.add(row)
            else:
                row.name, row.role, row.salt, row.pin_hash, row.active = name, role, salt, hash_pin(pin, salt), 1

    def operators(self) -> dict[str, str]:
        with self.db.read() as s:
            return {o.id: o.role for o in s.scalars(select(Operator).where(Operator.active == 1))}

    def operator_list(self) -> list[dict[str, str]]:
        with self.db.read() as s:
            return [{"id": o.id, "name": o.name, "role": o.role} for o in s.scalars(select(Operator).where(Operator.active == 1))]

    def check_pin(self, op_id: str, pin: str) -> bool:
        with self.db.read() as s:
            row = s.get(Operator, op_id)
        if row is None or not row.active:
            hash_pin(pin or "", "00" * 16)  # same work either way
            return False
        return hmac.compare_digest(hash_pin(pin or "", row.salt), row.pin_hash)


def provision(vessel: Vessel, registry: Registry, graph=None) -> dict[str, int]:
    """Make the registry match the vessel file. Safe to run at every start."""
    n = 0
    nodes = []
    for cam in vessel.cameras:
        registry.register_sensor(cam["id"], name=cam.get("name", cam["id"]), sensor_type=cam.get("sensor_type", "camera"),
                                 space=cam["space"], physical_id=cam.get("physical_id", cam["id"]),
                                 meta={k: cam[k] for k in ("view", "mount") if k in cam})
        n += 1
    for sen in vessel.sensors:
        registry.register_sensor(sen["id"], name=sen.get("name", sen["id"]), sensor_type=sen["sensor_type"], space=sen["space"],
                                 physical_id=sen.get("physical_id", sen["id"]), quantity=sen.get("quantity"),
                                 unit=sen.get("unit"), meta={k: v for k, v in sen.items() if k in
                                                             ("nominal", "min", "max", "noise", "warn_above", "warn_below", "engine")})
        n += 1
    snap = registry.snapshot()
    if graph is not None:
        for sid, info in snap.items():
            nodes.append({"id": f"sensor:{sid}", "type": "sensor", "ts": registry.clock.now(),
                          "payload": {k: info[k] for k in ("id", "name", "physical_id", "sensor_type", "space", "quantity", "unit", "key_id")}})
        graph.add(nodes=nodes)
    have = registry.operators()
    for op in vessel.operators:
        # The vessel file is the source of truth: a PIN changed there takes effect at the next start.
        if op.get("pin") and (op["id"] not in have or not registry.check_pin(op["id"], str(op["pin"]))):
            registry.set_operator(op["id"], op.get("name", op["id"]), op.get("role", "engineer"), str(op["pin"]))
    return {"sensors": n, "operators": len(registry.operators())}
