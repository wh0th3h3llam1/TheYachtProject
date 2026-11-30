from __future__ import annotations

import os
from dataclasses import dataclass, field


def _env(name: str, default: str | None = None) -> str | None:
    v = os.environ.get(name)
    return v if v not in (None, "") else default


@dataclass(frozen=True)
class Settings:
    database_url: str = field(default_factory=lambda: _env("DATABASE_URL", "postgresql://eris:eris@localhost:5432/eris"))
    # Optional: subscribe to a real Signal K server aboard, e.g. ws://boat.local:3000/signalk/v1/stream?subscribe=all
    signalk_url: str | None = field(default_factory=lambda: _env("SIGNALK_URL"))
    # Optional shared secret for ingest endpoints (header X-Ingest-Token).
    ingest_token: str | None = field(default_factory=lambda: _env("INGEST_TOKEN"))
    # AI: works without a key (rules + anomalies still run); answers need one.
    anthropic_model: str = field(default_factory=lambda: _env("ERIS_AI_MODEL", "claude-opus-5-5"))
    ai_enabled: bool = field(default_factory=lambda: _env("ERIS_AI", "on") != "off")
    cors_origins: str = field(default_factory=lambda: _env("CORS_ORIGINS", "*"))
    live_interval_s: float = field(default_factory=lambda: float(_env("LIVE_INTERVAL_S", "1.0")))


settings = Settings()
