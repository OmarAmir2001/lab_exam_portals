"""Lab master settings: one typed object, validated at startup. `.env.example` lists them all."""

import ipaddress
from functools import lru_cache
from ipaddress import IPv4Network, IPv6Network
from pathlib import Path
from zoneinfo import ZoneInfo

from exam_core.ids import LabId
from exam_core.logs import LogFormat
from exam_core.wavecode import KdfParams
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
_ENV = SettingsConfigDict(env_file=".env", env_prefix="MASTER_", extra="ignore")


def _require_absolute(value: Path | None) -> Path | None:
    if value is not None and not value.is_absolute():
        raise ValueError("must be an absolute path")
    return value


class DatabaseSettings(BaseSettings):
    """The subset migrations need."""

    DATA_DIR: Path  # holds master.db (+ -wal, -shm) and backups; absolute

    model_config = _ENV

    _abs = field_validator("DATA_DIR")(_require_absolute)

    @property
    def sqlite_path(self) -> Path:
        return self.DATA_DIR / "master.db"

    @property
    def backup_dir(self) -> Path:
        return self.DATA_DIR / "backups"


class Settings(DatabaseSettings):
    LAB_ID: LabId
    # The lab's PCs are managed on the proctor screen (Lab PCs). A PC on these networks shows up
    # there when its kiosk first opens, waiting for approval; any other address is refused.
    PC_NETWORKS: list[IPv4Network | IPv6Network] = Field(default_factory=list)
    LAB_CONFIG_PATH: Path | None = None  # an old lab.yaml, imported once (optional)
    KEYS_PATH: Path  # this master's private.json (mode 0600)
    DISTRIBUTOR_PUBLIC_KEY_PATH: Path  # the distributor's public.json, pinned at enrollment

    # --- talking to the distributor (outbound only, mutual TLS) ---------------------------
    DISTRIBUTOR_URL: str | None = None  # https://exams.institute.example:8443 ; None = no link
    SYNC_TLS_CERT: Path | None = None
    SYNC_TLS_KEY: Path | None = None
    SYNC_TLS_CA: Path | None = None
    SYNC_INTERVAL_SECONDS: int = Field(300, ge=5)
    SYNC_BACKOFF_MAX_SECONDS: int = Field(3600, ge=5)
    SYNC_TIMEOUT_SECONDS: float = Field(30.0, gt=0)
    PACKAGE_MAX_BYTES: int = Field(50 * 1024 * 1024, gt=0)
    MIN_KDF_OPSLIMIT: int = Field(KdfParams.interactive().opslimit, ge=1)
    MIN_KDF_MEMLIMIT: int = Field(KdfParams.interactive().memlimit, ge=8192)

    # --- listeners ------------------------------------------------------------------------
    PORTAL_HOST: str = "0.0.0.0"  # noqa: S104 - the lab-side interface; firewall: this port only
    PORTAL_PORT: int = Field(8443, gt=0, lt=65536)
    ADMIN_HOST: str = "0.0.0.0"  # noqa: S104 - answers only to ADMIN_ALLOWED_ADDRESSES
    ADMIN_PORT: int = Field(9443, gt=0, lt=65536)
    ADMIN_ALLOWED_ADDRESSES: list[IPAddress] = Field(min_length=1)  # the proctor station(s)
    TLS_CERT: Path | None = None  # server cert for both lab-side listeners (from our CA)
    TLS_KEY: Path | None = None

    TIMEZONE: str = "Africa/Cairo"  # how the proctor screen shows times and days

    # --- exam rules -----------------------------------------------------------------------
    GRACE_SECONDS: int = Field(5, ge=0, le=60)
    LATE_START_MINUTES: int = Field(10, ge=0, le=240)  # wave cutoff = open + duration + this
    TICK_SECONDS: float = Field(2.0, gt=0, le=30)  # timeout sweep and clock-floor heartbeat
    CLOCK_JUMP_WARN_SECONDS: int = Field(2, ge=1)
    ANSWER_MAX_BYTES: int = Field(16 * 1024, gt=0)
    # After a student submits (or time is up), their PC shows that for this long, then returns
    # to the sign-in screen for the next student.
    SEAT_RELEASE_SECONDS: int = Field(60, ge=0, le=3600)
    # Students sign in with their ID and exam password. Wrong tries in the last LOCK minutes
    # lock that student (and, at the PC limit, that PC) out until they age out; the proctor
    # can still check the student in.
    SIGN_IN_MAX_FAILURES: int = Field(5, ge=1, le=100)  # per student ID
    SIGN_IN_MAX_FAILURES_PER_PC: int = Field(10, ge=1, le=1000)
    SIGN_IN_LOCK_MINUTES: int = Field(10, ge=1, le=240)
    SIGN_IN_PARALLEL_CHECKS: int = Field(4, ge=1, le=64)  # password checks at once (CPU, memory)

    # --- proctor sign-in (accounts come from the distributor) -------------------------------
    PROCTOR_SESSION_HOURS: int = Field(12, ge=1, le=24)  # one exam day
    PROCTOR_LOGIN_MAX_FAILURES: int = Field(5, ge=1, le=100)  # per username, then per address x4
    PROCTOR_LOGIN_WINDOW_MINUTES: int = Field(15, ge=1, le=240)
    PROCTOR_COOKIE_SECURE: bool = True  # False only for plain-http demos
    # --- students' session tokens on the kiosk ----------------------------------------------
    STUDENT_TOKEN_HOURS: int = Field(12, ge=1, le=24)
    PORTAL_COOKIE_SECURE: bool = True  # False only for plain-http demos

    # --- backups ----------------------------------------------------------------------------
    BACKUP_DIR: Path | None = None  # default DATA_DIR/backups; better: a second disk
    BACKUP_EVERY_MINUTES: int = Field(5, ge=0, le=120)  # while a wave runs; 0 = off
    BACKUP_KEEP: int = Field(48, ge=1, le=1000)  # newest automatic copies kept
    # restore keys' public files for `lab-master-admin backup export` (docs/BACKUPS.md)
    BACKUP_RESTORE_KEYS: list[Path] = Field(default_factory=list, max_length=8)

    # --- monitoring (docs/MONITORING.md) --------------------------------------------------
    LOG_FORMAT: LogFormat = LogFormat.TEXT  # json: one object per line, for a log collector
    # Prometheus listener; off unless the port is set. Keep METRICS_HOST on 127.0.0.1 (a
    # scraper on this machine): never the students' interface.
    METRICS_HOST: str = "127.0.0.1"
    METRICS_PORT: int | None = Field(None, gt=0, lt=65536)
    METRICS_TOKEN: SecretStr | None = Field(None, min_length=32)
    METRICS_REFRESH_SECONDS: float = Field(10, ge=1, le=600)

    model_config = _ENV

    @field_validator("TIMEZONE")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        ZoneInfo(value)  # raises for an unknown zone: fail at startup
        return value

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.TIMEZONE)

    @property
    def backup_dir(self) -> Path:
        return self.BACKUP_DIR or self.DATA_DIR / "backups"

    @model_validator(mode="after")
    def _metrics_need_a_token(self) -> "Settings":
        if self.METRICS_PORT is not None and self.METRICS_TOKEN is None:
            raise ValueError("MASTER_METRICS_PORT needs MASTER_METRICS_TOKEN (32+ characters)")
        return self

    _abs_paths = field_validator(
        "LAB_CONFIG_PATH",
        "KEYS_PATH",
        "DISTRIBUTOR_PUBLIC_KEY_PATH",
        "SYNC_TLS_CERT",
        "SYNC_TLS_KEY",
        "SYNC_TLS_CA",
        "TLS_CERT",
        "TLS_KEY",
        "BACKUP_DIR",
    )(_require_absolute)

    @property
    def min_kdf(self) -> KdfParams:
        return KdfParams(opslimit=self.MIN_KDF_OPSLIMIT, memlimit=self.MIN_KDF_MEMLIMIT)

    @property
    def sync_enabled(self) -> bool:
        return self.DISTRIBUTOR_URL is not None


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # required fields come from the environment
