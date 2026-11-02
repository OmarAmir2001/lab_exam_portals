"""Storage shape (ORM tables). Uniqueness rules live here as constraints, not only in code.

API and page schemas are separate; repositories in this package map between them.
"""

import uuid
from datetime import datetime
from typing import Any, ClassVar

from sqlalchemy import (
    ARRAY,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from distributor.enums import (
    AuditAction,
    ExamStatus,
    PackageStatus,
    RecipeStatus,
    UploadStatus,
    UserRole,
)


def _enum(cls: type, name: str) -> Enum:
    return Enum(cls, name=name, values_callable=lambda e: [m.value for m in e])


class Base(DeclarativeBase):
    type_annotation_map: ClassVar[dict[Any, Any]] = {dict[str, Any]: JSONB, list[Any]: JSONB}


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _created() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


# ---- people, sessions ----------------------------------------------------------------------


class User(Base):
    __tablename__ = "users"
    id: Mapped[uuid.UUID] = _uuid_pk()
    username: Mapped[str] = mapped_column(String(64), unique=True)  # stored lower-case
    display_name: Mapped[str] = mapped_column(String(200))
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[UserRole] = mapped_column(_enum(UserRole, "user_role"))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = _created()


class ProctorLab(Base):
    """Which labs' proctor screens a proctor may sign in to."""

    __tablename__ = "proctor_labs"
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    lab_id: Mapped[str] = mapped_column(ForeignKey("labs.id", ondelete="CASCADE"), primary_key=True)


class Session(Base):
    __tablename__ = "sessions"
    id: Mapped[uuid.UUID] = _uuid_pk()
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)  # sha256 of the cookie
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    csrf_token: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = _created()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # last time the person re-entered their password ("confirm your password" for sensitive actions)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The refresh token rotates on every use; the one before is kept to spot a stolen copy.
    previous_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    __table_args__ = (
        Index("ix_sessions_user_id", "user_id"),
        Index("ix_sessions_previous_token_hash", "previous_token_hash"),
    )


class LoginFailure(Base):
    __tablename__ = "login_failures"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64))
    ip: Mapped[str] = mapped_column(String(64))
    at: Mapped[datetime] = _created()
    __table_args__ = (
        Index("ix_login_failures_username_at", "username", "at"),
        Index("ix_login_failures_ip_at", "ip", "at"),
    )


# ---- subjects and question banks ---------------------------------------------------------


class Subject(Base):
    __tablename__ = "subjects"
    id: Mapped[uuid.UUID] = _uuid_pk()
    code: Mapped[str] = mapped_column(String(32), unique=True)
    title: Mapped[str] = mapped_column(String(200))
    chapters: Mapped[list[int]] = mapped_column(ARRAY(Integer))


class SubjectOwner(Base):
    __tablename__ = "subject_owners"
    subject_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("subjects.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )


class Image(Base):
    __tablename__ = "images"
    sha256: Mapped[str] = mapped_column(String(64), primary_key=True)  # content-addressed
    media_type: Mapped[str] = mapped_column(String(32))
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = _created()


class Upload(Base):
    __tablename__ = "uploads"
    id: Mapped[uuid.UUID] = _uuid_pk()
    subject_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("subjects.id", ondelete="CASCADE"))
    uploaded_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    filename: Mapped[str] = mapped_column(String(255))
    content_hash: Mapped[str] = mapped_column(String(64))  # sha256 of xlsx + zip
    status: Mapped[UploadStatus] = mapped_column(_enum(UploadStatus, "upload_status"))
    issues: Mapped[list[Any]] = mapped_column(JSONB)
    drafts: Mapped[list[Any]] = mapped_column(JSONB)  # [{sheet, row, draft}]
    image_names: Mapped[dict[str, Any]] = mapped_column(JSONB)  # casefolded name -> sha256
    rejected_file: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    created_at: Mapped[datetime] = _created()
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    __table_args__ = (
        # Re-uploading the same files while one is pending returns the pending one.
        Index(
            "uq_uploads_pending_content",
            "subject_id",
            "content_hash",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
    )


class Question(Base):
    """One row per question *version*. Exactly one current version per question ID."""

    __tablename__ = "questions"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    subject_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("subjects.id", ondelete="CASCADE"))
    type: Mapped[str] = mapped_column(String(32))
    chapter: Mapped[int] = mapped_column(Integer)
    difficulty: Mapped[str] = mapped_column(String(16))
    public: Mapped[dict[str, Any]] = mapped_column(JSONB)  # exam_core PublicQuestion
    key: Mapped[dict[str, Any]] = mapped_column(JSONB)  # exam_core AnswerKey: never leaves here
    image_sha256: Mapped[str | None] = mapped_column(ForeignKey("images.sha256"), nullable=True)
    image_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    content_hash: Mapped[str] = mapped_column(String(64))  # unchanged re-import = no new version
    # The live version. A retired question has none: its last version keeps retired_at and is
    # hidden from the bank and from new exams, but stays for marking exams that used it.
    is_current: Mapped[bool] = mapped_column(Boolean)
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    upload_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("uploads.id"), nullable=True)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = _created()
    __table_args__ = (
        Index("uq_questions_current", "id", unique=True, postgresql_where=text("is_current")),
        Index("ix_questions_bank", "subject_id", "type", "chapter", "difficulty"),
    )


class Recipe(Base):
    __tablename__ = "recipes"
    id: Mapped[uuid.UUID] = _uuid_pk()
    subject_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("subjects.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(200))
    rules: Mapped[dict[str, Any]] = mapped_column(JSONB)  # exam_core Recipe
    status: Mapped[RecipeStatus] = mapped_column(_enum(RecipeStatus, "recipe_status"))
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = _created()
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    __table_args__ = (UniqueConstraint("subject_id", "name", name="uq_recipes_subject_name"),)


# ---- labs, exams, packages ---------------------------------------------------------------


class Lab(Base):
    __tablename__ = "labs"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    location: Mapped[str] = mapped_column(String(200), server_default="", default="")
    seat_count: Mapped[int] = mapped_column(Integer)  # planned seats, set by the coordinator
    # What the lab master reports on each sync (its Lab PCs page): PCs in use, out of service,
    # waiting for approval. None until it first reports.
    working_pcs: Mapped[int | None] = mapped_column(Integer, nullable=True)
    out_of_service_pcs: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pending_pcs: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pcs_reported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # the master's latest accepted signed request (monitoring: a lab that has gone quiet)
    last_contact_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Removed by the coordinator after it had exams: kept for their history and results, but
    # offered for no new exam and its master can't sync. (A never-used lab is deleted instead.)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    __table_args__ = (CheckConstraint("seat_count > 0", name="ck_labs_seat_count"),)

    @property
    def capacity(self) -> int:
        """Students per wave: the working PCs the master reported, else the planned seats."""
        return self.working_pcs if self.working_pcs else self.seat_count


class LabEnrollment(Base):
    __tablename__ = "lab_enrollments"
    id: Mapped[uuid.UUID] = _uuid_pk()
    lab_id: Mapped[str] = mapped_column(ForeignKey("labs.id", ondelete="CASCADE"))
    signing_public: Mapped[bytes] = mapped_column(LargeBinary)
    encryption_public: Mapped[bytes] = mapped_column(LargeBinary)
    enrolled_at: Mapped[datetime] = _created()
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    __table_args__ = (
        Index(
            "uq_lab_enrollments_active",
            "lab_id",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )


class Exam(Base):
    __tablename__ = "exams"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    subject_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("subjects.id"))
    recipe_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("recipes.id"))
    title: Mapped[str] = mapped_column(String(200))
    duration_seconds: Mapped[int] = mapped_column(Integer)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    valid_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[ExamStatus] = mapped_column(_enum(ExamStatus, "exam_status"))
    created_at: Mapped[datetime] = _created()
    # first publish, never cleared: once labs could download it, the exam can't be deleted
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # "Run again": the exam this one re-runs (make-up or re-sit), and whether its packages must
    # leave out every question the original used.
    rerun_of: Mapped[str | None] = mapped_column(
        ForeignKey("exams.id", ondelete="SET NULL", name="fk_exams_rerun_of"), nullable=True
    )
    avoid_previous_questions: Mapped[bool] = mapped_column(
        Boolean, server_default=text("false"), default=False
    )
    __table_args__ = (
        CheckConstraint("duration_seconds > 0", name="ck_exams_duration"),
        CheckConstraint("valid_until > valid_from", name="ck_exams_window"),
    )


class ExamLab(Base):
    __tablename__ = "exam_labs"
    exam_id: Mapped[str] = mapped_column(
        ForeignKey("exams.id", ondelete="CASCADE"), primary_key=True
    )
    lab_id: Mapped[str] = mapped_column(ForeignKey("labs.id"), primary_key=True)


class ExamWave(Base):
    __tablename__ = "exam_waves"
    exam_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    lab_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    scheduled_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cutoff: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    wave_code: Mapped[str] = mapped_column(String(32))  # shown to the coordinator only
    __table_args__ = (
        ForeignKeyConstraint(
            ["exam_id", "lab_id"], ["exam_labs.exam_id", "exam_labs.lab_id"], ondelete="CASCADE"
        ),
        CheckConstraint("number >= 1", name="ck_exam_waves_number"),
    )


class RosterEntry(Base):
    __tablename__ = "roster_entries"
    exam_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    student_id: Mapped[str] = mapped_column(String(32), primary_key=True)  # once per exam
    lab_id: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(200))
    wave: Mapped[int] = mapped_column(Integer)
    # exam_core.student_auth hash of the student's exam password (goes into the package)
    password_hash: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # a generated password, kept (like wave codes) so the coordinator can hand it out; None for
    # a password provided by the roster source (only its hash is ever stored)
    exam_password: Mapped[str | None] = mapped_column(String(16), nullable=True)
    __table_args__ = (
        ForeignKeyConstraint(
            ["exam_id", "lab_id", "wave"],
            ["exam_waves.exam_id", "exam_waves.lab_id", "exam_waves.number"],
            ondelete="CASCADE",
            name="fk_roster_entries_wave",
        ),
        Index("ix_roster_entries_lab", "exam_id", "lab_id"),
    )


class Package(Base):
    __tablename__ = "packages"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)  # the sealed package_id
    exam_id: Mapped[str] = mapped_column(String(64))
    lab_id: Mapped[str] = mapped_column(String(32))
    status: Mapped[PackageStatus] = mapped_column(_enum(PackageStatus, "package_status"))
    data: Mapped[bytes] = mapped_column(LargeBinary)
    sha256: Mapped[str] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(Integer)
    question_refs: Mapped[list[Any]] = mapped_column(JSONB)  # [[id, version], ...] in the pool
    issues: Mapped[list[Any]] = mapped_column(JSONB)  # pool warnings at build time
    valid_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    built_at: Mapped[datetime] = _created()
    __table_args__ = (
        ForeignKeyConstraint(
            ["exam_id", "lab_id"], ["exam_labs.exam_id", "exam_labs.lab_id"], ondelete="CASCADE"
        ),
        Index(
            "uq_packages_current",
            "exam_id",
            "lab_id",
            unique=True,
            postgresql_where=text("status <> 'superseded'"),
        ),
    )


class PackageQuestion(Base):
    """Which question versions went into which package. The database refuses to delete a
    version that is in any package: marks are computed against exactly that version."""

    __tablename__ = "package_questions"
    package_id: Mapped[str] = mapped_column(
        ForeignKey("packages.id", ondelete="CASCADE"), primary_key=True
    )
    question_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    __table_args__ = (
        ForeignKeyConstraint(
            ["question_id", "version"],
            ["questions.id", "questions.version"],
            ondelete="RESTRICT",
            name="fk_package_questions_question",
        ),
        Index("ix_package_questions_question", "question_id", "version"),
    )


class ResultsFile(Base):
    """A wave's sealed results as received from a master. Stored once; receipts are re-sent."""

    __tablename__ = "results_files"
    results_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    lab_id: Mapped[str] = mapped_column(ForeignKey("labs.id"))
    exam_id: Mapped[str] = mapped_column(String(64))
    # RESTRICT: a package (and so its exam) with results can never be deleted
    package_id: Mapped[str] = mapped_column(
        ForeignKey("packages.id", ondelete="RESTRICT", name="fk_results_files_package")
    )
    wave: Mapped[int] = mapped_column(Integer)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    sha256: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)  # opened ResultsPayload
    receipt: Mapped[bytes] = mapped_column(LargeBinary)
    received_at: Mapped[datetime] = _created()
    __table_args__ = (UniqueConstraint("exam_id", "lab_id", "wave", name="uq_results_files_wave"),)


class SyncNonce(Base):
    __tablename__ = "sync_nonces"
    lab_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    nonce: Mapped[str] = mapped_column(String(32), primary_key=True)  # PK = replay protection
    seen_at: Mapped[datetime] = _created()
    __table_args__ = (Index("ix_sync_nonces_seen_at", "seen_at"),)


class SystemSetting(Base):
    """Settings the coordinator changes from the web console (not deployment settings, which
    live in .env). One row per setting; the value is validated by its controller."""

    __tablename__ = "system_settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[str] = mapped_column(String(64))


class ExamPlan(Base):
    """An exam engine plan as uploaded (one row per exam) with its latest check and the result of
    applying it. Holds exam definitions and counts, never students' names or passwords."""

    __tablename__ = "exam_plans"
    id: Mapped[uuid.UUID] = _uuid_pk()
    filename: Mapped[str] = mapped_column(String(200))
    sha256: Mapped[str] = mapped_column(String(64))
    data: Mapped[bytes] = mapped_column(LargeBinary)
    uploaded_by: Mapped[str] = mapped_column(String(64))
    uploaded_at: Mapped[datetime] = _created()
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    check_report: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    apply_report: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    __table_args__ = (Index("ix_exam_plans_uploaded_at", "uploaded_at"),)


class AuditEntry(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = _created()
    actor: Mapped[str] = mapped_column(String(64))  # username, "lab:<id>" or "cli"
    action: Mapped[AuditAction] = mapped_column(_enum(AuditAction, "audit_action"))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB)
    __table_args__ = (Index("ix_audit_log_at", "at"),)
