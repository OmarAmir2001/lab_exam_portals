from enum import StrEnum


class UserRole(StrEnum):
    DOCTOR = "doctor"
    ADMIN = "admin"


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
    ROSTER_IMPORTED = "roster_imported"
    PACKAGES_BUILT = "packages_built"
    PACKAGES_PUBLISHED = "packages_published"
    PACKAGE_DOWNLOADED = "package_downloaded"
    RESULTS_RECEIVED = "results_received"
    WAVE_CODES_VIEWED = "wave_codes_viewed"
