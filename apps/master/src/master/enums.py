from enum import StrEnum


class PackageState(StrEnum):
    READY = "ready"
    SUPERSEDED = "superseded"


class WaveState(StrEnum):
    """SCHEDULED -> OPEN (code entered) -> CLOSING -> SEALED -> EXPORTED -> ACKNOWLEDGED."""

    SCHEDULED = "scheduled"
    OPEN = "open"
    CLOSING = "closing"
    SEALED = "sealed"
    EXPORTED = "exported"
    ACKNOWLEDGED = "acknowledged"


RUNNING_WAVE_STATES = frozenset({WaveState.OPEN, WaveState.CLOSING})


class SessionState(StrEnum):
    """CHECKED_IN -> STARTED -> SUBMITTED | LOCKED_BY_TIMEOUT."""

    CHECKED_IN = "checked_in"
    STARTED = "started"
    SUBMITTED = "submitted"
    LOCKED_BY_TIMEOUT = "locked_by_timeout"


ACTIVE_SESSION_STATES = frozenset({SessionState.CHECKED_IN, SessionState.STARTED})


class EventKind(StrEnum):
    PACKAGE_IMPORTED = "package_imported"
    PACKAGE_REJECTED = "package_rejected"
    PACKAGE_SUPERSEDED = "package_superseded"
    WAVE_OPENED = "wave_opened"
    WAVE_CODE_WRONG = "wave_code_wrong"
    WAVE_REOPENED = "wave_reopened"
    WAVE_CLOSING = "wave_closing"
    WAVE_SEALED = "wave_sealed"
    CHECKED_IN = "checked_in"
    SEAT_MOVED = "seat_moved"
    ROSTER_ADDED = "roster_added"
    SESSION_STARTED = "session_started"
    SESSION_SUBMITTED = "session_submitted"
    SESSION_LOCKED = "session_locked"
    RESULTS_UPLOADED = "results_uploaded"
    RESULTS_ACKNOWLEDGED = "results_acknowledged"
    SYNC_FAILED = "sync_failed"
    CLOCK_JUMP = "clock_jump"
    CLOCK_BEHIND_FLOOR = "clock_behind_floor"
    BACKUP = "backup"
