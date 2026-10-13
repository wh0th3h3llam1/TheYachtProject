"""Settings, read once from the environment (and a git-ignored ``.env`` in the project root).

Every knob has a safe local default so ``eris_monitor serve`` works with no configuration.
Secrets (the cloud model key) are only ever read from the environment and are never logged.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("YW_ROOT") or PACKAGE_DIR.parents[2])


def load_dotenv(path: Path) -> None:
    """Minimal KEY=VALUE loader. Existing environment variables win; values are never printed."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _f(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


def _i(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def _b(name: str, default: bool) -> bool:
    return os.environ.get(name, "1" if default else "0").strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    root: Path = ROOT
    var_dir: Path = field(default_factory=lambda: ROOT / "var")
    database_url: str = ""
    vessel_file: Path = field(default_factory=lambda: ROOT / "config" / "vessel.yaml")
    policy_file: Path = field(default_factory=lambda: PACKAGE_DIR / "governor" / "policy.yaml")
    alert_policy_file: Path = field(default_factory=lambda: PACKAGE_DIR / "alerts" / "policy.yaml")
    procedures_file: Path = field(default_factory=lambda: ROOT / "data" / "procedures" / "library.json")
    models_dir: Path = field(default_factory=lambda: ROOT / "models")
    web_dist: Path = field(default_factory=lambda: ROOT / "frontend" / "dist")

    bus: str = "inproc"  # inproc | mqtt
    mqtt_host: str = "127.0.0.1"
    mqtt_port: int = 1884
    api_host: str = "127.0.0.1"
    api_port: int = 8600

    process_fps: float = 5.0
    process_width: int = 640
    buffer_seconds: float = 120.0
    buffer_fps: float = 10.0
    buffer_width: int = 960
    jpeg_quality: int = 80
    evidence_pre_s: float = 10.0
    evidence_post_s: float = 10.0
    retention_days: int = 90
    evidence_max_mb: int = 2048     # evidence folder budget; oldest closed-alarm files go first
    frame_buffer: str = "memory"  # memory | disk (disk is shared between containers)

    llm_cloud_base_url: str = "https://api.tokenfactory.nebius.com/v1"
    llm_cloud_model: str = "google/gemma-3-27b-it"
    llm_cloud_vision_model: str = "google/gemma-3-27b-it"
    llm_cloud_api_key: str = ""
    llm_local_base_url: str = "http://127.0.0.1:8620/v1"
    llm_local_model: str = "llama-3.2-3b-instruct"
    llm_timeout_s: float = 20.0
    llm_enabled: bool = True

    # Optional shore/cloud copy. Empty: records are queued in the outbox table and nothing is sent (no network).
    shore_url: str = ""
    sync_batch: int = 50            # records per POST
    sync_max_rows: int = 50_000     # outbox cap; sent rows go first, unsent alarms are never dropped
    sync_max_age_days: float = 30.0  # sent rows older than this are deleted
    sync_timeout_s: float = 10.0
    auth_required: bool = True
    # This repository ships a demonstration vessel: the engine is a model and the cameras play recordings or a
    # drawn scene. In demo mode every alert left open by an earlier run is closed at start-up and by the "reset"
    # scenario. Set YW_DEMO_MODE=0 on a vessel with live sensors: alerts from live sources are then kept.
    demo_mode: bool = True

    @property
    def keys_dir(self) -> Path:
        return self.var_dir / "keys"

    @property
    def evidence_dir(self) -> Path:
        return self.var_dir / "evidence"

    @property
    def buffer_dir(self) -> Path:
        return self.var_dir / "buffer"

    @property
    def export_dir(self) -> Path:
        return self.var_dir / "exports"

    @property
    def backup_dir(self) -> Path:
        return self.var_dir / "backups"

    def ensure_dirs(self) -> None:
        for d in (self.var_dir, self.keys_dir, self.evidence_dir, self.export_dir, self.backup_dir):
            d.mkdir(parents=True, exist_ok=True)


def load_settings(**overrides) -> Settings:
    load_dotenv(ROOT / ".env")
    env = os.environ
    s = Settings()
    if env.get("YW_VAR_DIR"):
        s.var_dir = Path(env["YW_VAR_DIR"])
    s.database_url = env.get("YW_DATABASE_URL", "")
    if env.get("YW_VESSEL_FILE"):
        s.vessel_file = Path(env["YW_VESSEL_FILE"])
    if env.get("YW_POLICY_FILE"):
        s.policy_file = Path(env["YW_POLICY_FILE"])
    if env.get("YW_PROCEDURES_FILE"):
        s.procedures_file = Path(env["YW_PROCEDURES_FILE"])
    if env.get("YW_MODELS_DIR"):
        s.models_dir = Path(env["YW_MODELS_DIR"])
    s.bus = env.get("YW_BUS", s.bus)
    s.mqtt_host = env.get("YW_MQTT_HOST", s.mqtt_host)
    s.mqtt_port = _i("YW_MQTT_PORT", s.mqtt_port)
    s.api_host = env.get("YW_API_HOST", s.api_host)
    s.api_port = _i("YW_API_PORT", s.api_port)
    s.process_fps = _f("YW_PROCESS_FPS", s.process_fps)
    s.process_width = _i("YW_PROCESS_WIDTH", s.process_width)
    s.buffer_seconds = _f("YW_BUFFER_SECONDS", s.buffer_seconds)
    s.buffer_fps = _f("YW_BUFFER_FPS", s.buffer_fps)
    s.buffer_width = _i("YW_BUFFER_WIDTH", s.buffer_width)
    s.evidence_pre_s = _f("YW_EVIDENCE_PRE_S", s.evidence_pre_s)
    s.evidence_post_s = _f("YW_EVIDENCE_POST_S", s.evidence_post_s)
    s.retention_days = _i("YW_RETENTION_DAYS", s.retention_days)
    s.evidence_max_mb = _i("YW_EVIDENCE_MAX_MB", s.evidence_max_mb)
    s.frame_buffer = env.get("YW_FRAME_BUFFER", s.frame_buffer)
    s.llm_cloud_base_url = env.get("YW_LLM_CLOUD_BASE_URL", s.llm_cloud_base_url)
    s.llm_cloud_model = env.get("YW_LLM_CLOUD_MODEL", s.llm_cloud_model)
    s.llm_cloud_vision_model = env.get("YW_LLM_CLOUD_VISION_MODEL", s.llm_cloud_vision_model)
    s.llm_cloud_api_key = env.get("YW_LLM_CLOUD_API_KEY") or env.get("NEBIUS_API_KEY", "")
    s.llm_local_base_url = env.get("YW_LLM_LOCAL_BASE_URL", s.llm_local_base_url)
    s.llm_local_model = env.get("YW_LLM_LOCAL_MODEL", s.llm_local_model)
    s.llm_timeout_s = _f("YW_LLM_TIMEOUT_S", s.llm_timeout_s)
    s.llm_enabled = _b("YW_LLM_ENABLED", s.llm_enabled)
    s.shore_url = (env.get("YW_SHORE_URL") or env.get("SHORE_URL") or s.shore_url).strip()
    s.sync_batch = _i("YW_SYNC_BATCH", s.sync_batch)
    s.sync_max_rows = _i("YW_SYNC_MAX_ROWS", s.sync_max_rows)
    s.sync_max_age_days = _f("YW_SYNC_MAX_AGE_DAYS", s.sync_max_age_days)
    s.sync_timeout_s = _f("YW_SYNC_TIMEOUT_S", s.sync_timeout_s)
    s.auth_required = _b("YW_AUTH_REQUIRED", s.auth_required)
    s.demo_mode = _b("YW_DEMO_MODE", s.demo_mode)
    for k, v in overrides.items():
        setattr(s, k, v)
    if not s.database_url:
        s.database_url = f"sqlite:///{(s.var_dir / 'eris_monitor.db').as_posix()}"
    return s
