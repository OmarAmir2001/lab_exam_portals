"""Stable outcome codes. Pages and the sync API return these; messages are mapped in one place."""

from enum import StrEnum


class Signal(StrEnum):
    # auth
    BAD_CREDENTIALS = "bad_credentials"
    PROCTOR_ACCOUNT = "proctor_account"  # a proctor tried the distributor's pages
    PASSWORD_WRONG = "password_wrong"  # noqa: S105 - a signal name: the password re-check failed
    TOO_MANY_ATTEMPTS = "too_many_attempts"
    NOT_SIGNED_IN = "not_signed_in"
    CSRF_FAILED = "csrf_failed"
    NETWORK_NOT_ALLOWED = "network_not_allowed"
    NOT_FOUND = "not_found"
    # uploads and banks
    UPLOAD_TOO_LARGE = "upload_too_large"
    UPLOAD_WRONG_TYPE = "upload_wrong_type"
    UPLOAD_NOT_PENDING = "upload_not_pending"
    UPLOAD_HAS_NO_QUESTIONS = "upload_has_no_questions"
    UPLOAD_APPROVED = "upload_approved"
    UPLOAD_DISCARDED = "upload_discarded"
    NO_TYPES_CHOSEN = "no_types_chosen"
    # recipes
    RECIPE_INVALID = "recipe_invalid"
    RECIPE_NAME_TAKEN = "recipe_name_taken"
    RECIPE_LOCKED = "recipe_locked"
    RECIPE_TOO_THIN = "recipe_too_thin"
    RECIPE_SAVED = "recipe_saved"
    RECIPE_APPROVED = "recipe_approved"
    # sync API
    SYNC_UNAUTHORIZED = "sync_unauthorized"
    SYNC_REPLAYED = "sync_replayed"
    SYNC_RATE_LIMITED = "sync_rate_limited"
    RESULTS_TOO_LARGE = "results_too_large"
    RESULTS_REJECTED = "results_rejected"
    RESULTS_CONFLICT = "results_conflict"  # a different file for a wave already received
    # results pages
    MARKING_FAILED = "marking_failed"  # results refer to something the bank does not hold
    # health
    OK = "ok"
    NOT_READY = "not_ready"


class SignalError(Exception):
    """An expected failure with a stable code (bad input, missing resource, conflict)."""

    def __init__(self, signal: Signal, detail: str = "") -> None:
        super().__init__(detail or signal.value)
        self.signal = signal
        self.detail = detail
