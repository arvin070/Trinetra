"""Centralized TRINETRA configuration read from environment variables.

``TRINETRA_*`` variables take precedence; the historical ``DFAP_*`` names are
accepted as fallbacks so existing deployments keep working. Secrets are never
given defaults, never printed by ``repr`` and never written to logs.
"""
from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field, fields
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dfap.trinetra.errors import ConfigurationError

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off", ""}


def _env(name: str, legacy: str | None = None, default: str | None = None) -> str | None:
    value = os.environ.get(f"TRINETRA_{name}")
    if value is None:
        # M17: Docker/Kubernetes secrets - TRINETRA_<NAME>_FILE names a file holding the value
        path = os.environ.get(f"TRINETRA_{name}_FILE")
        if path:
            try:
                value = Path(path).read_text(encoding="utf-8").strip()
            except OSError:
                raise ConfigurationError(f"TRINETRA_{name}_FILE cannot be read") from None
    if value is None and legacy:
        value = os.environ.get(legacy)
    return default if value is None else value


def _bool(name, legacy=None, default="false") -> bool:
    raw = (_env(name, legacy, default) or "").strip().lower()
    if raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    raise ConfigurationError(f"TRINETRA_{name} must be a boolean")


def _int(name, default, low, high, legacy=None) -> int:
    raw = _env(name, legacy, str(default))
    try:
        value = int(str(raw).strip())
    except ValueError:
        raise ConfigurationError(f"TRINETRA_{name} must be an integer") from None
    if not low <= value <= high:
        raise ConfigurationError(f"TRINETRA_{name} must be between {low} and {high}")
    return value


def _float(name, default, low, high) -> float:
    raw = _env(name, None, str(default))
    try:
        value = float(str(raw).strip())
    except ValueError:
        raise ConfigurationError(f"TRINETRA_{name} must be a number") from None
    if not low <= value <= high:
        raise ConfigurationError(f"TRINETRA_{name} must be between {low} and {high}")
    return value


@dataclass(frozen=True)
class TrinetraSettings:
    data_dir: Path = Path("data/trinetra")
    database_path: Path = Path("data/trinetra/trinetra.sqlite3")
    log_level: str = "INFO"
    log_format: str = "json"
    demo_mode: bool = False
    allowed_origins: tuple[str, ...] = ()
    # Upload and parsing limits (laptop profile).
    max_upload_bytes: int = 25 * 1024 * 1024
    max_records_per_source: int = 250_000
    max_columns: int = 256
    max_xlsx_uncompressed_bytes: int = 200 * 1024 * 1024
    ingest_workers: int = 2
    ingest_queue_size: int = 16
    quarantine_malformed_ratio: float = 0.5
    default_source_timezone: str | None = None
    ollama_base_url: str = "http://127.0.0.1:11434"
    # Orchestration (M04) limits.
    orchestration_workers: int = 2
    orchestration_queue_size: int = 64
    max_active_workflows: int = 16
    max_active_workflows_per_case: int = 4
    max_tasks_per_workflow: int = 50
    task_timeout_seconds: float = 300.0
    workflow_timeout_seconds: float = 3600.0
    max_task_attempts: int = 3
    retry_backoff_seconds: float = 1.0
    max_agent_output_bytes: int = 4 * 1024 * 1024
    approval_ttl_hours: int = 72
    context_retention_days: int = 365
    api_rate_per_minute: int = 120
    # Model abstraction layer: no model name is built in; local only unless approved.
    local_model_name: str | None = None
    model_timeout_seconds: float = 60.0
    approved_external_model_providers: tuple[str, ...] = ()
    # Hosted (external) chat provider, OpenAI-compatible: used for evidence only when its name is listed in
    # approved_external_model_providers. The API key is read from the environment variable *named* here.
    hosted_model_provider: str | None = None
    hosted_model_url: str | None = None
    hosted_model_name: str | None = None
    hosted_model_api_key_env: str | None = None
    # AI Investigation Assistant (M14).
    assistant_retention_days: int = 30
    embedding_model: str | None = None
    # Security and privacy (M15). Key material is secret: never shown by public_dict or repr.
    evidence_keys: str | None = field(default=None, repr=False)
    evidence_key_file: str | None = None
    backup_keys: str | None = field(default=None, repr=False)
    backup_key_file: str | None = None
    require_encryption_at_rest: bool = False
    isolate_parsing: bool = False
    parse_memory_mb: int = 1024
    parse_cpu_seconds: int = 120
    session_idle_minutes: int = 30
    session_absolute_hours: int = 12
    mfa_required_roles: tuple[str, ...] = ("ADMIN", "SUPERVISOR", "LEGAL_OFFICER", "AUDITOR")
    login_max_failures: int = 5
    login_lockout_minutes: int = 15
    password_min_length: int = 12
    require_https: bool = False
    trust_forwarded_proto: bool = False
    client_rate_per_minute: int = 1200
    login_rate_per_minute: int = 10
    # Secret: supplied only through the environment / secret manager.
    audit_key: bytes | None = field(default=None, repr=False)

    def require_audit_key(self) -> bytes:
        if not self.audit_key or len(self.audit_key) < 32:
            raise ConfigurationError("TRINETRA_AUDIT_KEY (>=32 bytes) is required")
        return self.audit_key

    def public_dict(self) -> dict:
        """Configuration safe to show operators: secrets are reported only as present/absent."""
        out = {}
        for item in fields(self):
            value = getattr(self, item.name)
            if item.name in {"audit_key", "evidence_keys", "backup_keys"}:
                out[f"{item.name}_configured"] = value is not None
                continue
            out[item.name] = str(value) if isinstance(value, Path) else value
        return out

    @classmethod
    def from_env(cls) -> "TrinetraSettings":
        data_dir = Path(_env("DATA_DIR", default="data/trinetra"))
        level = (_env("LOG_LEVEL", default="INFO") or "INFO").upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ConfigurationError("TRINETRA_LOG_LEVEL is invalid")
        fmt = (_env("LOG_FORMAT", default="json") or "json").lower()
        if fmt not in {"json", "text"}:
            raise ConfigurationError("TRINETRA_LOG_FORMAT must be json or text")
        tz = _env("DEFAULT_SOURCE_TIMEZONE")
        if tz:
            try:
                ZoneInfo(tz)
            except (ZoneInfoNotFoundError, ValueError):
                raise ConfigurationError("TRINETRA_DEFAULT_SOURCE_TIMEZONE is not a known zone") from None
        key = _env("AUDIT_KEY")
        origins = tuple(o.strip() for o in (_env("ALLOWED_ORIGINS", "DFAP_ALLOWED_ORIGINS", "") or "").split(",")
                        if o.strip())
        if "*" in origins:
            raise ConfigurationError("Wildcard CORS origins are not permitted")
        return cls(
            data_dir=data_dir,
            database_path=Path(_env("DATABASE_PATH", default=str(data_dir / "trinetra.sqlite3"))),
            log_level=level, log_format=fmt,
            demo_mode=_bool("DEMO_MODE", "DFAP_DEMO_MODE"),
            allowed_origins=origins,
            max_upload_bytes=_int("MAX_UPLOAD_BYTES", 25 * 1024 * 1024, 1, 512 * 1024 * 1024),
            max_records_per_source=_int("MAX_RECORDS_PER_SOURCE", 250_000, 1, 5_000_000),
            max_columns=_int("MAX_COLUMNS", 256, 1, 4096),
            max_xlsx_uncompressed_bytes=_int("MAX_XLSX_UNCOMPRESSED_BYTES", 200 * 1024 * 1024,
                                             1, 2 * 1024 * 1024 * 1024),
            ingest_workers=_int("INGEST_WORKERS", 2, 1, 16),
            ingest_queue_size=_int("INGEST_QUEUE_SIZE", 16, 1, 1024),
            quarantine_malformed_ratio=_float("QUARANTINE_MALFORMED_RATIO", 0.5, 0.0, 1.0),
            default_source_timezone=tz,
            ollama_base_url=_env("OLLAMA_BASE_URL", "OLLAMA_BASE_URL", "http://127.0.0.1:11434"),
            orchestration_workers=_int("ORCHESTRATION_WORKERS", 2, 1, 32),
            orchestration_queue_size=_int("ORCHESTRATION_QUEUE_SIZE", 64, 1, 10_000),
            max_active_workflows=_int("MAX_ACTIVE_WORKFLOWS", 16, 1, 1000),
            max_active_workflows_per_case=_int("MAX_ACTIVE_WORKFLOWS_PER_CASE", 4, 1, 100),
            max_tasks_per_workflow=_int("MAX_TASKS_PER_WORKFLOW", 50, 1, 500),
            task_timeout_seconds=_float("TASK_TIMEOUT_SECONDS", 300.0, 0.01, 86_400.0),
            workflow_timeout_seconds=_float("WORKFLOW_TIMEOUT_SECONDS", 3600.0, 0.1, 604_800.0),
            max_task_attempts=_int("MAX_TASK_ATTEMPTS", 3, 1, 10),
            retry_backoff_seconds=_float("RETRY_BACKOFF_SECONDS", 1.0, 0.0, 3600.0),
            max_agent_output_bytes=_int("MAX_AGENT_OUTPUT_BYTES", 4 * 1024 * 1024, 1024, 256 * 1024 * 1024),
            approval_ttl_hours=_int("APPROVAL_TTL_HOURS", 72, 1, 24 * 90),
            context_retention_days=_int("CONTEXT_RETENTION_DAYS", 365, 1, 36_500),
            api_rate_per_minute=_int("API_RATE_PER_MINUTE", 120, 1, 100_000),
            local_model_name=_env("LOCAL_MODEL", "OLLAMA_MODEL"),
            model_timeout_seconds=_float("MODEL_TIMEOUT_SECONDS", 60.0, 0.1, 3600.0),
            approved_external_model_providers=tuple(
                p.strip() for p in (_env("APPROVED_EXTERNAL_MODEL_PROVIDERS", default="") or "").split(",")
                if p.strip()),
            hosted_model_provider=_env("HOSTED_MODEL_PROVIDER"),
            hosted_model_url=_env("HOSTED_MODEL_URL"),
            hosted_model_name=_env("HOSTED_MODEL_NAME"),
            hosted_model_api_key_env=_env("HOSTED_MODEL_API_KEY_ENV"),
            assistant_retention_days=_int("ASSISTANT_RETENTION_DAYS", 30, 1, 3650),
            embedding_model=_env("EMBEDDING_MODEL"),
            evidence_keys=_env("EVIDENCE_KEYS"),
            evidence_key_file=_env("EVIDENCE_KEY_FILE"),
            backup_keys=_env("BACKUP_KEYS"),
            backup_key_file=_env("BACKUP_KEY_FILE"),
            require_encryption_at_rest=_bool("REQUIRE_ENCRYPTION_AT_REST"),
            isolate_parsing=_bool("ISOLATE_PARSING", default="true"),
            parse_memory_mb=_int("PARSE_MEMORY_MB", 1024, 64, 65_536),
            parse_cpu_seconds=_int("PARSE_CPU_SECONDS", 120, 1, 86_400),
            session_idle_minutes=_int("SESSION_IDLE_MINUTES", 30, 1, 1440),
            session_absolute_hours=_int("SESSION_ABSOLUTE_HOURS", 12, 1, 168),
            mfa_required_roles=tuple(r.strip().upper() for r in (_env(
                "MFA_REQUIRED_ROLES", default="ADMIN,SUPERVISOR,LEGAL_OFFICER,AUDITOR") or "").split(",") if r.strip()),
            login_max_failures=_int("LOGIN_MAX_FAILURES", 5, 1, 100),
            login_lockout_minutes=_int("LOGIN_LOCKOUT_MINUTES", 15, 1, 1440),
            password_min_length=_int("PASSWORD_MIN_LENGTH", 12, 8, 256),
            require_https=_bool("REQUIRE_HTTPS"),
            trust_forwarded_proto=_bool("TRUST_FORWARDED_PROTO"),
            client_rate_per_minute=_int("CLIENT_RATE_PER_MINUTE", 1200, 1, 1_000_000),
            login_rate_per_minute=_int("LOGIN_RATE_PER_MINUTE", 10, 1, 10_000),
            audit_key=key.encode() if key else None,
        )


_lock = threading.Lock()
_settings: TrinetraSettings | None = None


def get_settings() -> TrinetraSettings:
    global _settings
    with _lock:
        if _settings is None:
            _settings = TrinetraSettings.from_env()
        return _settings


def reset_settings() -> None:
    """Forget cached settings (tests and configuration reloads)."""
    global _settings
    with _lock:
        _settings = None
