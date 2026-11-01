"""Stable outcome codes for the portal and admin APIs. The UI maps codes to messages."""

from enum import StrEnum


class Signal(StrEnum):
    OK = "ok"
    NOT_READY = "not_ready"
    # portal
    WRONG_SEAT = "wrong_seat"  # this PC isn't one of the lab's PCs (not on its network)
    PC_PENDING = "pc_pending"  # a new PC on the lab network, not approved yet
    PC_OUT_OF_SERVICE = "pc_out_of_service"
    SEAT_IN_USE = "seat_in_use"  # a seat number another PC already has
    NOT_CHECKED_IN = "not_checked_in"
    WRONG_CREDENTIALS = "wrong_credentials"  # unknown ID or wrong password: never says which
    TOO_MANY_ATTEMPTS = "too_many_attempts"
    ALREADY_SIGNED_IN = "already_signed_in"  # this student is at another PC
    SIGN_IN_AGAIN = "sign_in_again"  # this browser isn't (or no longer) the one bound to the exam
    WAVE_NOT_OPEN = "wave_not_open"
    WAVE_NEEDS_CODE = "wave_needs_code"  # after a restart: the proctor re-enters the wave code
    NOT_STARTED = "not_started"
    ALREADY_FINISHED = "already_finished"
    TIME_UP = "time_up"
    UNKNOWN_QUESTION = "unknown_question"
    INVALID_ANSWER = "invalid_answer"
    SAVED = "saved"
    STALE = "stale"  # an older write arrived after a newer one: ignored, not an error
    # admin
    NOT_FOUND = "not_found"
    NOT_ON_ROSTER = "not_on_roster"
    WRONG_WAVE = "wrong_wave"
    SEAT_TAKEN = "seat_taken"
    NO_FREE_SEAT = "no_free_seat"
    UNKNOWN_SEAT = "unknown_seat"
    WAVE_CODE_WRONG = "wave_code_wrong"
    WAVE_STATE = "wave_state"  # the action does not fit the wave's state
    OUTSIDE_WINDOW = "outside_window"  # package not valid at this time
    ANOTHER_WAVE_RUNNING = "another_wave_running"
    STUDENTS_STILL_WRITING = "students_still_writing"
    ALREADY_ON_ROSTER = "already_on_roster"
    CSRF_FAILED = "csrf_failed"
    FORBIDDEN = "forbidden"
    BACKUP_FAILED = "backup_failed"  # the copy failed its integrity check; nothing was kept


class SignalError(Exception):
    def __init__(self, signal: Signal, detail: str = "") -> None:
        super().__init__(detail or signal.value)
        self.signal = signal
        self.detail = detail
