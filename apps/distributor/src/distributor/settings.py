"""Distributor settings: one typed object, validated at startup. `.env.example` lists them all."""

import ipaddress
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from exam_core.limits import ImportLimits
from exam_core.logs import LogFormat
from exam_core.tokens import TokenSigner
from exam_core.wavecode import KdfParams
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from distributor.enums import RosterSourceKind

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


JWT_ISSUER = "momtahan-distributor"
WEB_AUDIENCE = "distributor-web"

_ENV = SettingsConfigDict(env_file=".env", env_prefix="DISTRIBUTOR_", extra="ignore")


class DatabaseSettings(BaseSettings):
    """The subset migrations need; the apps use the full `Settings`."""

    DATABASE_URL: SecretStr  # postgresql+asyncpg://user:pass@host:5432/db — no default
    DB_POOL_SIZE: int = Field(10, gt=0)
    DB_MAX_OVERFLOW: int = Field(5, ge=0)
    DB_STATEMENT_TIMEOUT_MS: int = Field(30_000, gt=0)

    model_config = _ENV


class Settings(DatabaseSettings):
    APP_NAME: str = "Lab Exam Distributor"
    APP_VERSION: str = "0.1.0"
    DEBUG: bool = False

    # --- doctors' web pages ---------------------------------------------------------------
    WEB_HOST: str = "127.0.0.1"
    WEB_PORT: int = Field(8000, gt=0, lt=65536)
    WEB_ALLOWED_NETWORKS: list[IPNetwork] = Field(
        default_factory=lambda: [
            ipaddress.ip_network(n)
            for n in ("127.0.0.0/8", "::1/128", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
        ]
    )
    TIMEZONE: str = "Africa/Cairo"  # how the institute reads and types exam times
    # Sign-in: a short-lived JWT (access) plus a rotating refresh token whose hash is the server
    # session; ending the session (sign out, remove access) works at once.
    JWT_SECRET: SecretStr = Field(
        min_length=43
    )  # e.g. python -c "import secrets; print(secrets.token_urlsafe(48))"
    ACCESS_TOKEN_MINUTES: int = Field(15, ge=1, le=60)
    SESSION_COOKIE_NAME: str = "exam_session"  # the access token
    REFRESH_COOKIE_NAME: str = "exam_refresh"
    SESSION_COOKIE_SECURE: bool = True
    SESSION_TTL_MINUTES: int = Field(480, gt=0)  # how long a sign-in lasts (the refresh token)
    LOGIN_MAX_FAILURES: int = Field(5, gt=0)
    PASSWORD_CONFIRM_MINUTES: int = Field(5, ge=1, le=60)  # re-check window, sensitive actions
    # How often distributor-web checks for results due for removal. It only removes anything if
    # the coordinator switched automatic removal on (Admin console -> Settings); off by default.
    RETENTION_CHECK_MINUTES: int = Field(60, ge=5, le=1440)
    # `distributor-admin backup` (nightly, docs/BACKUPS.md): encrypted, signed archives. Keep
    # them no longer than the results retention period, and copy them off the server.
    BACKUP_DIR: Path | None = None
    BACKUP_KEEP_DAYS: int = Field(30, ge=1, le=3650)
    # public files of the restore keys each archive is sealed to (`backup-key create`); the
    # private halves stay off this server. Backups refuse to run without one.
    BACKUP_RESTORE_KEYS: list[Path] = Field(default_factory=list, max_length=8)
    PG_BIN_DIR: Path | None = None  # pg_dump / pg_restore of the server's major version
    # where restore tests create their throwaway database (needs CREATEDB); default: the
    # DATABASE_URL server's `postgres` database
    RESTORE_TEST_SERVER_URL: SecretStr | None = None
    LOGIN_FAILURE_WINDOW_MINUTES: int = Field(15, gt=0)
    ARGON2_TIME_COST: int = Field(3, ge=1)
    ARGON2_MEMORY_COST_KIB: int = Field(65536, ge=8192)
    ARGON2_PARALLELISM: int = Field(1, ge=1)

    # --- question bank imports ------------------------------------------------------------
    IMPORT_XLSX_MAX_BYTES: int = Field(5 * 1024 * 1024, gt=0)
    IMPORT_ZIP_MAX_BYTES: int = Field(50 * 1024 * 1024, gt=0)
    IMPORT_MAX_ROWS_PER_SHEET: int = Field(1000, gt=0)

    # --- packages -------------------------------------------------------------------------
    POOL_FACTOR: float = Field(2.5, ge=1.0, le=10.0)
    WAVE_KDF_OPSLIMIT: int = Field(KdfParams.moderate().opslimit, ge=1)
    WAVE_KDF_MEMLIMIT: int = Field(KdfParams.moderate().memlimit, ge=8192)
    # private.json from `exam-tools keygen --role distributor`; needed to build packages
    DISTRIBUTOR_KEYS_PATH: Path | None = None

    # --- master sync API (mutual TLS) -----------------------------------------------------
    SYNC_HOST: str = "0.0.0.0"  # noqa: S104 - the one internet-facing listener, mTLS only
    SYNC_PORT: int = Field(8443, gt=0, lt=65536)
    SYNC_TLS_CERT: Path | None = None
    SYNC_TLS_KEY: Path | None = None
    SYNC_TLS_CA: Path | None = None
    SYNC_TLS_CRL: Path | None = None
    SYNC_MAX_CLOCK_SKEW_SECONDS: int = Field(300, gt=0)
    SYNC_RATE_LIMIT_PER_MINUTE: int = Field(60, gt=0)
    RESULTS_MAX_BYTES: int = Field(20 * 1024 * 1024, gt=0)

    # --- the exam engine's roster source (docs/ROSTER_API.md) -----------------------------
    # none: rosters are uploaded by hand; simulated: synthetic students (demo, never a real exam);
    # http: the institute's roster API.
    ROSTER_SOURCE: RosterSourceKind = RosterSourceKind.NONE
    ROSTER_API_URL: str | None = None  # e.g. https://sis.example.edu/api/roster/v1
    ROSTER_API_TOKEN: SecretStr | None = None
    ROSTER_API_TIMEOUT_SECONDS: float = Field(20, gt=0, le=120)
    ROSTER_SIMULATED_STUDENTS: int = Field(60, ge=1, le=2000)  # per course

    # --- monitoring (docs/MONITORING.md) --------------------------------------------------
    LOG_FORMAT: LogFormat = LogFormat.TEXT  # json: one object per line, for Loki
    # Each process's Prometheus listener; off unless its port is set. It answers only the
    # bearer token, on METRICS_HOST (keep it 127.0.0.1 unless the scraper is elsewhere).
    METRICS_HOST: str = "127.0.0.1"
    WEB_METRICS_PORT: int | None = Field(None, gt=0, lt=65536)
    SYNC_METRICS_PORT: int | None = Field(None, gt=0, lt=65536)
    METRICS_TOKEN: SecretStr | None = Field(None, min_length=32)
    METRICS_REFRESH_SECONDS: int = Field(30, ge=5, le=600)

    model_config = _ENV

    @model_validator(mode="after")
    def _roster_api(self) -> "Settings":
        if self.ROSTER_SOURCE is RosterSourceKind.HTTP:
            token = self.ROSTER_API_TOKEN.get_secret_value() if self.ROSTER_API_TOKEN else ""
            if not self.ROSTER_API_URL or not token:
                raise ValueError("ROSTER_SOURCE=http needs ROSTER_API_URL and ROSTER_API_TOKEN")
            url = urlsplit(self.ROSTER_API_URL)
            local = url.hostname in ("127.0.0.1", "localhost", "::1")
            if url.scheme != "https" and not (url.scheme == "http" and local):
                raise ValueError("ROSTER_API_URL must be https:// (students' data travels on it)")
        return self

    @model_validator(mode="after")
    def _metrics_need_a_token(self) -> "Settings":
        if (self.WEB_METRICS_PORT or self.SYNC_METRICS_PORT) and self.METRICS_TOKEN is None:
            raise ValueError("a metrics port needs METRICS_TOKEN (32+ random characters)")
        return self

    @field_validator("BACKUP_RESTORE_KEYS")
    @classmethod
    def _absolute_list(cls, value: list[Path]) -> list[Path]:
        if any(not p.is_absolute() for p in value):
            raise ValueError("must be absolute paths")
        return value

    def pg_tool(self, name: str) -> str:
        return str(self.PG_BIN_DIR / name) if self.PG_BIN_DIR else name

    @field_validator(
        "DISTRIBUTOR_KEYS_PATH", "SYNC_TLS_CERT", "SYNC_TLS_KEY", "SYNC_TLS_CA", "SYNC_TLS_CRL"
    )
    @classmethod
    def _absolute(cls, value: Path | None) -> Path | None:
        if value is not None and not value.is_absolute():
            raise ValueError("must be an absolute path")
        return value

    @field_validator("TIMEZONE")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        ZoneInfo(value)  # raises for an unknown zone: fail at startup
        return value

    @property
    def token_signer(self) -> TokenSigner:
        return TokenSigner(self.JWT_SECRET.get_secret_value().encode(), JWT_ISSUER)

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.TIMEZONE)

    @property
    def import_limits(self) -> ImportLimits:
        return ImportLimits(
            xlsx_max_bytes=self.IMPORT_XLSX_MAX_BYTES,
            images_zip_max_bytes=self.IMPORT_ZIP_MAX_BYTES,
            max_rows_per_sheet=self.IMPORT_MAX_ROWS_PER_SHEET,
        )

    @property
    def wave_kdf(self) -> KdfParams:
        return KdfParams(opslimit=self.WAVE_KDF_OPSLIMIT, memlimit=self.WAVE_KDF_MEMLIMIT)


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # required fields come from the environment
