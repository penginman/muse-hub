"""Application settings loaded from environment variables / .env."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
ENV_FILE = BACKEND_DIR / ".env"

# Publicly known placeholder / default secret values shipped in example
# files and docs. In production these are equivalent to no secret at all
# (jwt_secret also derives the Fernet key for stored credentials), so
# startup refuses them instead of silently running forgeable.
_PLACEHOLDER_MARKERS = (
    "replace", "please-change", "change-me", "change_me", "change-this",
    "placeholder", "example", "your-", "your_", "todo", "xxxx",
    "default-secret", "dev-secret", "test-secret", "insecure",
)
_WEAK_SECRETS = {
    "secret", "jwt-secret", "super-secret", "secret-key", "muse-hub-secret",
    "admin", "admin123", "admin1234", "password", "password123",
    "12345678", "87654321", "123456789", "letmein123", "changeme",
}


def _looks_like_placeholder(value: str) -> bool:
    """True for example/default secret values that must never run live."""
    lowered = (value or "").strip().lower()
    return lowered in _WEAK_SECRETS or any(
        marker in lowered for marker in _PLACEHOLDER_MARKERS)


class Settings(BaseSettings):
    """Runtime configuration; every secret must come from the environment."""

    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "Muse Hub"
    app_version: str = "1.1.18+pengin.1"
    environment: str = "development"
    debug: bool = False
    log_level: str = "INFO"
    # Structured JSON log lines by default; LOG_FORMAT=text for plain text.
    log_format: str = "json"

    jwt_secret: str = Field(min_length=16)
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = Field(default=720, ge=1, le=10080)
    # Unified per-agent token lifetime; rotation stamps expires_at.
    # 0 disables expiry. Env: AGENT_TOKEN_TTL_DAYS.
    agent_token_ttl_days: int = Field(default=90, ge=0, le=3650)

    admin_username: str = Field(default="admin", min_length=1, max_length=64)
    admin_password: str = Field(min_length=8, max_length=128)
    enable_passwordless_login: bool = False
    # CDP cookie seeding into cloud Chromium expands the credential
    # surface, so the fork keeps it off until explicitly enabled.
    # Env: ENABLE_CDP_COOKIE_INJECTION.
    enable_cdp_cookie_injection: bool = False

    db_path: str = "./data/muse.db"
    db_pool_size: int = Field(default=10, ge=1, le=100)
    db_max_overflow: int = Field(default=20, ge=0, le=200)
    db_pool_timeout_seconds: float = Field(default=10.0, ge=1.0, le=120.0)
    # Automatic consistent DB snapshots (VACUUM INTO) with 7-day + 4-week
    # rotation and a pre-upgrade snapshot. Env: ENABLE_BACKUP / BACKUP_DIR
    # (empty = backups/ beside the DB) / BACKUP_INTERVAL_HOURS.
    enable_backup: bool = True
    backup_dir: str = ""
    backup_interval_hours: int = Field(default=24, ge=1, le=720)
    # Attachment GC: unreferenced uploads are deleted only after a grace
    # period (a just-uploaded file may not be attached yet). Quota is a
    # watermark, not a hard cap: 0 = unlimited, otherwise GC reports
    # warn/over levels so disk growth is visible before it bites.
    # Env: ENABLE_ATTACHMENT_GC / ATTACHMENT_GC_INTERVAL_HOURS /
    # ATTACHMENT_GC_GRACE_DAYS / UPLOADS_QUOTA_BYTES /
    # UPLOADS_QUOTA_WARN_PERCENT.
    enable_attachment_gc: bool = True
    attachment_gc_interval_hours: int = Field(default=24, ge=1, le=720)
    attachment_gc_grace_days: int = Field(default=7, ge=0, le=365)
    uploads_quota_bytes: int = Field(default=0, ge=0)
    uploads_quota_warn_percent: int = Field(default=80, ge=1, le=100)

    wb2api_base_url: str = "http://127.0.0.1:7863/v1"
    wb2api_api_key: str = ""
    wb2api_timeout_seconds: float = Field(default=60.0, ge=1, le=600)

    public_base_url: str = "http://127.0.0.1:8910"
    cors_origins: str = "*"

    context_window_messages: int = Field(default=20, ge=2, le=100)
    # Auto "seen" reaction added to the trigger message when a run starts;
    # empty disables it. Env: SEEN_REACTION_EMOJI.
    seen_reaction_emoji: str = "👀"
    # Long agent work (refactors, builds) routinely runs many minutes.
    # Only give up after this long with NO new session activity, and never
    # wait past the absolute cap. Env: MUSE_REPLY_IDLE_TIMEOUT_SECONDS /
    # MUSE_REPLY_MAX_SECONDS.
    muse_reply_idle_timeout_seconds: float = Field(default=600.0, ge=30.0, le=7200.0)
    muse_reply_max_seconds: float = Field(default=7200.0, ge=60.0, le=86400.0)
    context_pull_enabled: bool = True
    # Per-channel shared workspaces; empty = beside the SQLite DB.
    shared_workspace_dir: str = ""
    quota_refresh_interval_seconds: float = Field(default=300.0, ge=30.0, le=3600.0)
    quota_stale_seconds: float = Field(default=900.0, ge=60.0, le=86400.0)
    enable_quota_refresh: bool = True
    dispatch_pool_fanout: int = Field(default=3, ge=1, le=10)
    enable_hosted_runner: bool = True
    hosted_runner_interval_seconds: float = Field(default=2.0, ge=0.2, le=300)
    approval_pin: str = ""
    enable_muse_direct_runner: bool = True
    enable_scheduler: bool = True
    scheduler_interval_seconds: float = Field(default=2.0, ge=0.2, le=300)
    muse_direct_runner_interval_seconds: float = Field(default=0.5, ge=0.2, le=300)
    muse_direct_approval_interval_seconds: float = Field(default=8.0, ge=0.5, le=300)
    muse_approval_request_timeout_seconds: float = Field(default=30.0, ge=5.0, le=120.0)
    muse_cookie_auto_refresh_enabled: bool = True
    muse_cookie_refresh_backoff_seconds: str = "120,300,900,1800"
    muse_cookie_refresh_scan_interval_seconds: float = Field(default=30.0, ge=5.0, le=600.0)
    muse_cookie_refresh_headless_timeout_seconds: float = Field(default=25.0, ge=5.0, le=120.0)
    muse_default_proxy: str = ""
    static_dir: str = "../frontend/dist"
    novnc_dir: str = "/usr/share/novnc"

    @model_validator(mode="after")
    def _reject_placeholder_secrets_in_production(self) -> "Settings":
        """Refuse to start production on example/default secrets."""
        if self.environment.strip().lower() not in ("production", "prod"):
            return self
        bad = [
            name for name, value in (
                ("JWT_SECRET", self.jwt_secret),
                ("ADMIN_PASSWORD", self.admin_password),
            ) if _looks_like_placeholder(value)
        ]
        if self.jwt_secret == self.admin_password:
            bad.append("JWT_SECRET/ADMIN_PASSWORD 不能相同")
        if bad:
            raise ValueError(
                "生产环境拒绝使用占位/默认密钥启动，请设置强随机值："
                + ", ".join(bad))
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Build and cache the process-wide settings instance."""
    return Settings()


settings = get_settings()
