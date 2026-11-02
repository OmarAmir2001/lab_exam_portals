from enum import StrEnum


class UserRole(StrEnum):
    DOCTOR = "doctor"
    ADMIN = "admin"
    PROCTOR = "proctor"  # signs in only on the proctor screens of the labs assigned to them


class UploadStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    DISCARDED = "discarded"


class RecipeStatus(StrEnum):
    DRAFT = "draft"
    APPROVED = "approved"


class ExamStatus(StrEnum):
    DRAFT = "draft"
    BUILT = "built"
    PUBLISHED = "published"
    CANCELLED = "cancelled"  # published, then withdrawn before any results arrived


class PackageStatus(StrEnum):
    BUILT = "built"
    PUBLISHED = "published"
    SUPERSEDED = "superseded"


class AuditAction(StrEnum):
    LOGIN = "login"
    LOGIN_FAILED = "login_failed"
    LOGOUT = "logout"
    UPLOAD = "upload"
    UPLOAD_APPROVED = "upload_approved"
    UPLOAD_DISCARDED = "upload_discarded"
    RECIPE_SAVED = "recipe_saved"
    RECIPE_APPROVED = "recipe_approved"
    LAB_ENROLLED = "lab_enrolled"
    LAB_REVOKED = "lab_revoked"
    LAB_REMOVED = "lab_removed"
    LAB_RESTORED = "lab_restored"
    EXAM_PLAN_UPLOADED = "exam_plan_uploaded"
    EXAM_PLAN_APPLIED = "exam_plan_applied"
    REFRESH_TOKEN_REUSED = "refresh_token_reused"  # noqa: S105 - an audit event name
    ROSTER_IMPORTED = "roster_imported"
    PACKAGES_BUILT = "packages_built"
    PACKAGES_PUBLISHED = "packages_published"
    PACKAGE_DOWNLOADED = "package_downloaded"
    RESULTS_RECEIVED = "results_received"
    WAVE_CODES_VIEWED = "wave_codes_viewed"
    USER_CREATED = "user_created"
    USER_UPDATED = "user_updated"
    PASSWORD_CHANGED = "password_changed"  # noqa: S105 - an audit action name, not a secret
    SUBJECT_CREATED = "subject_created"
    SUBJECT_OWNER_ADDED = "subject_owner_added"
    SUBJECT_OWNER_REMOVED = "subject_owner_removed"
    LAB_SAVED = "lab_saved"
    EXAM_CREATED = "exam_created"
    RESULTS_EXPORTED = "results_exported"
    PASSWORD_CONFIRMED = "password_confirmed"  # noqa: S105 - an audit action name, not a secret
    PASSWORD_CONFIRM_FAILED = "password_confirm_failed"  # noqa: S105 - an audit action name
    QUESTION_RETIRED = "question_retired"
    QUESTION_RESTORED = "question_restored"
    QUESTION_DELETED = "question_deleted"
    EXAM_DELETED = "exam_deleted"
    EXAM_CANCELLED = "exam_cancelled"
    EXAM_ARCHIVED = "exam_archived"
    EXAM_UNARCHIVED = "exam_unarchived"
    RETENTION_CHANGED = "retention_changed"
    RESULTS_PURGED = "results_purged"
    EXAM_LAB_ADDED = "exam_lab_added"
    EXAM_LAB_REMOVED = "exam_lab_removed"
    EXAM_UPDATED = "exam_updated"
    STUDENT_PASSWORDS_VIEWED = "student_passwords_viewed"


class RosterSourceKind(StrEnum):
    """Where the exam engine gets course rosters (settings: ROSTER_SOURCE)."""

    NONE = "none"  # rosters are uploaded by hand
    SIMULATED = "simulated"  # synthetic students: demos only, never a real exam
    HTTP = "http"  # the institute's roster API (docs/ROSTER_API.md)
