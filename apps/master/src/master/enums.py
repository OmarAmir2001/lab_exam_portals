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


class PcStatus(StrEnum):
    PENDING = "pending"  # seen on the lab network, waiting for the proctor or IT to approve it
    ACTIVE = "active"  # approved, with a seat number
    OUT_OF_SERVICE = "out_of_service"  # broken or not to be used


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
    SIGN_IN_FAILED = "sign_in_failed"
    SEAT_MOVED = "seat_moved"
    PC_RECONNECTED = "pc_reconnected"
    ROSTER_ADDED = "roster_added"
    SESSION_STARTED = "session_started"
    SESSION_SUBMITTED = "session_submitted"
    SESSION_LOCKED = "session_locked"
    RESULTS_UPLOADED = "results_uploaded"
    RESULTS_ACKNOWLEDGED = "results_acknowledged"
    RESULTS_RESEND = "results_resend"  # lab IT: send acknowledged results again (dist. restore)
    SYNC_FAILED = "sync_failed"
    CLOCK_JUMP = "clock_jump"
    CLOCK_BEHIND_FLOOR = "clock_behind_floor"
    BACKUP = "backup"
    PC_SEEN = "pc_seen"
    PC_APPROVED = "pc_approved"
    PC_CHANGED = "pc_changed"
    PC_REMOVED = "pc_removed"
    PROCTOR_SIGNED_IN = "proctor_signed_in"
    PROCTOR_SIGN_IN_FAILED = "proctor_sign_in_failed"
    PROCTOR_SIGNED_OUT = "proctor_signed_out"
    PROCTORS_UPDATED = "proctors_updated"


class ProctorSource(StrEnum):
    DISTRIBUTOR = "distributor"  # managed by the coordinator; replaced on every sync
    LOCAL = "local"  # emergency account made on this master (lab-master-admin); never synced away
