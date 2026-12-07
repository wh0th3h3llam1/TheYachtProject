"""Ed25519 signatures for sensor statements and governor decisions.

Each physical sensor has its own key pair. The private half stays with the process that
speaks for that sensor (the perception service for a camera, the telemetry gateway for an
engine sensor); only the public half is in the sensor registry that the governor reads.
A statement is signed over the canonical JSON of every field except ``sig``, so changing
any field, including the confidence, the class or the timestamp, breaks the signature.
"""
from __future__ import annotations

import base64
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from .util import canonical_json, sha256_hex


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"), validate=True)


def public_bytes(pub: Ed25519PublicKey) -> bytes:
    return pub.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def key_id_of(public_b64: str) -> str:
    return sha256_hex(_unb64(public_b64))[:16]


def signing_bytes(payload: dict[str, Any]) -> bytes:
    return canonical_json({k: v for k, v in payload.items() if k != "sig"})


@dataclass
class Signer:
    """Holds one private key and signs dictionaries with it."""

    name: str
    _key: Ed25519PrivateKey

    @classmethod
    def generate(cls, name: str) -> "Signer":
        return cls(name, Ed25519PrivateKey.generate())

    @classmethod
    def from_seed(cls, name: str, seed: bytes) -> "Signer":
        return cls(name, Ed25519PrivateKey.from_private_bytes(seed))

    @property
    def public_b64(self) -> str:
        return _b64(public_bytes(self._key.public_key()))

    @property
    def key_id(self) -> str:
        return key_id_of(self.public_b64)

    def seed(self) -> bytes:
        return self._key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                       serialization.NoEncryption())

    def sign(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Return a copy of ``payload`` with ``key_id`` and ``sig`` filled in."""
        out = {k: v for k, v in payload.items() if k != "sig"}
        out["key_id"] = self.key_id
        out["sig"] = _b64(self._key.sign(signing_bytes(out)))
        return out


def verify(public_b64: str, payload: dict[str, Any]) -> bool:
    """True only if ``payload['sig']`` is a valid signature by ``public_b64`` over the payload."""
    sig = payload.get("sig")
    if not sig or not isinstance(sig, str):
        return False
    try:
        Ed25519PublicKey.from_public_bytes(_unb64(public_b64)).verify(_unb64(sig), signing_bytes(payload))
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


class KeyStore:
    """Private keys on disk, one file per identity, readable only by the service account."""

    def __init__(self, directory: Path) -> None:
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._cache: dict[str, Signer] = {}

    def _path(self, name: str) -> Path:
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in name)
        return self.dir / f"{safe}.key"

    def has(self, name: str) -> bool:
        return name in self._cache or self._path(name).exists()

    def get(self, name: str, create: bool = True) -> Signer:
        if name in self._cache:
            return self._cache[name]
        path = self._path(name)
        if path.exists():
            signer = Signer.from_seed(name, _unb64(path.read_text(encoding="ascii").strip()))
        elif create:
            signer = Signer.generate(name)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(_b64(signer.seed()), encoding="ascii")
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, path)
        else:
            raise KeyError(f"no key for {name}")
        self._cache[name] = signer
        return signer

    def rotate(self, name: str) -> Signer:
        """Replace an identity's key. The registry must be updated with the new public key."""
        self._cache.pop(name, None)
        path = self._path(name)
        if path.exists():
            path.unlink()
        return self.get(name)


class MemoryKeyStore(KeyStore):
    """Keys that live only in memory, for tests and the replay harness."""

    def __init__(self) -> None:  # noqa: D401 - no directory
        self._cache = {}

    def has(self, name: str) -> bool:
        return name in self._cache

    def get(self, name: str, create: bool = True) -> Signer:
        if name not in self._cache:
            if not create:
                raise KeyError(f"no key for {name}")
            self._cache[name] = Signer.generate(name)
        return self._cache[name]

    def rotate(self, name: str) -> Signer:
        self._cache.pop(name, None)
        return self.get(name)
