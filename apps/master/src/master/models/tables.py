"""Storage shape. Every table is STRICT; uniqueness and states are enforced by the database."""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from master.enums import PackageState, PcStatus, ProctorSource, SessionState, WaveState
from master.models.types import EnumText, Flag, JsonText, UtcDateTime

STRICT = {"sqlite_strict": True}


def _in(column: str, enum_cls: type) -> str:
    values = ", ".join(f"'{m.value}'" for m in enum_cls)
    return f"{column} IN ({values})"


class Base(DeclarativeBase):
    pass


class MetaValue(Base):
    """Small key/value facts, e.g. the clock floor."""

    __tablename__ = "meta"
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    __table_args__ = (STRICT,)


class Package(Base):
    __tablename__ = "packages"
    package_id: Mapped[str] = mapped_column(Text, primary_key=True)  # PK = replay protection
    exam_id: Mapped[str] = mapped_column(Text)
    state: Mapped[PackageState] = mapped_column(EnumText(PackageState))
    data: Mapped[bytes] = mapped_column(LargeBinary)  # the sealed file, as received
    sha256: Mapped[str] = mapped_column(Text)
    meta: Mapped[dict[str, Any]] = mapped_column(JsonText)  # opened PackageMeta (roster, waves)
    valid_from: Mapped[datetime] = mapped_column(UtcDateTime)
    valid_until: Mapped[datetime] = mapped_column(UtcDateTime)
    received_at: Mapped[datetime] = mapped_column(UtcDateTime)
    __table_args__ = (
        CheckConstraint(_in("state", PackageState), name="ck_packages_state"),
        Index(
            "uq_packages_ready_exam", "exam_id", unique=True, sqlite_where=text("state = 'ready'")
        ),
        STRICT,
    )


class RejectedPackage(Base):
    __tablename__ = "rejected_packages"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(UtcDateTime)
    sha256: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
    __table_args__ = (STRICT,)


class Wave(Base):
    __tablename__ = "waves"
    package_id: Mapped[str] = mapped_column(
        ForeignKey("packages.package_id", ondelete="CASCADE"), primary_key=True
    )
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    state: Mapped[WaveState] = mapped_column(EnumText(WaveState))
    opened_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    cutoff: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    closing_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    sealed_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    __table_args__ = (
        CheckConstraint(_in("state", WaveState), name="ck_waves_state"),
        CheckConstraint("number >= 1", name="ck_waves_number"),
        STRICT,
    )


class RosterEntry(Base):
    __tablename__ = "roster"
    package_id: Mapped[str] = mapped_column(Text, primary_key=True)
    student_id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    wave: Mapped[int] = mapped_column(Integer)
    added_at_desk: Mapped[bool] = mapped_column(Flag, default=False)
    # Argon2id of the student's exam password (exam_core.student_auth); None: the proctor
    # checks this student in.
    password_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    __table_args__ = (
        ForeignKeyConstraint(
            ["package_id", "wave"], ["waves.package_id", "waves.number"], ondelete="CASCADE"
        ),
        Index("ix_roster_student", "student_id"),
        STRICT,
    )


class Proctor(Base):
    """Who may use the proctor screen: from the distributor (the coordinator's People page) or a
    local emergency account. Only an Argon2id password hash is kept."""

    __tablename__ = "proctors"
    username: Mapped[str] = mapped_column(Text, primary_key=True)
    display_name: Mapped[str] = mapped_column(Text)
    password_hash: Mapped[str] = mapped_column(Text)
    source: Mapped[ProctorSource] = mapped_column(EnumText(ProctorSource))
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime)
    __table_args__ = (
        CheckConstraint(_in("source", ProctorSource), name="ck_proctors_source"),
        STRICT,
    )


class ProctorSession(Base):
    """A proctor's sign-in. The JWT cookie names it; deleting the row ends it at once."""

    __tablename__ = "proctor_sessions"
    id: Mapped[str] = mapped_column(Text, primary_key=True)  # random, in the JWT's `sid`
    username: Mapped[str] = mapped_column(Text, ForeignKey("proctors.username", ondelete="CASCADE"))
    csrf_token: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    expires_at: Mapped[datetime] = mapped_column(UtcDateTime)
    __table_args__ = (Index("ix_proctor_sessions_username", "username"), STRICT)


class ProctorLoginFailure(Base):
    __tablename__ = "proctor_login_failures"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(UtcDateTime)
    username: Mapped[str] = mapped_column(Text)
    address: Mapped[str] = mapped_column(Text)
    __table_args__ = (
        Index("ix_proctor_login_failures_username", "username", "at"),
        Index("ix_proctor_login_failures_address", "address", "at"),
        STRICT,
    )


class SignInFailure(Base):
    """A wrong ID or password typed at a PC; recent ones lock that student and that PC out for a
    while. Never holds what was typed as the password."""

    __tablename__ = "sign_in_failures"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(UtcDateTime)
    seat: Mapped[int] = mapped_column(Integer)
    student_id: Mapped[str | None] = mapped_column(Text, nullable=True)  # None: not a valid ID
    __table_args__ = (
        Index("ix_sign_in_failures_student", "student_id", "at"),
        Index("ix_sign_in_failures_seat", "seat", "at"),
        STRICT,
    )


class ExamSession(Base):
    __tablename__ = "sessions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    package_id: Mapped[str] = mapped_column(Text)
    wave: Mapped[int] = mapped_column(Integer)
    student_id: Mapped[str] = mapped_column(Text)
    seat: Mapped[int] = mapped_column(Integer)
    state: Mapped[SessionState] = mapped_column(EnumText(SessionState))
    seed: Mapped[str | None] = mapped_column(Text, nullable=True)
    paper: Mapped[dict[str, Any] | None] = mapped_column(JsonText, nullable=True)  # exam_core Paper
    checked_in_at: Mapped[datetime] = mapped_column(UtcDateTime)
    started_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    deadline: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    seat_moves: Mapped[list[Any]] = mapped_column(JsonText, default=list)
    last_seq: Mapped[int] = mapped_column(Integer, default=0)
    # which browser may act for this session (controllers/seat_access.py)
    token_bound: Mapped[bool] = mapped_column(Flag, default=False, server_default=text("0"))
    token_version: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    __table_args__ = (
        UniqueConstraint("package_id", "student_id", name="uq_sessions_student"),
        Index(
            "uq_sessions_active_seat",
            "package_id",
            "wave",
            "seat",
            unique=True,
            sqlite_where=text("state IN ('checked_in', 'started')"),
        ),
        ForeignKeyConstraint(
            ["package_id", "student_id"],
            ["roster.package_id", "roster.student_id"],
            ondelete="CASCADE",
        ),
        CheckConstraint(_in("state", SessionState), name="ck_sessions_state"),
        CheckConstraint(
            "state = 'checked_in' OR (started_at IS NOT NULL AND deadline IS NOT NULL "
            "AND paper IS NOT NULL)",
            name="ck_sessions_started_has_paper",
        ),
        STRICT,
    )


class Answer(Base):
    """One row per student per question; a write only replaces it with a newer sequence number."""

    __tablename__ = "answers"
    session_id: Mapped[int] = mapped_column(
        ForeignKey("sessions.id", ondelete="CASCADE"), primary_key=True
    )
    question_id: Mapped[str] = mapped_column(Text, primary_key=True)
    answer: Mapped[dict[str, Any]] = mapped_column(JsonText)  # exam_core StudentAnswer
    seq: Mapped[int] = mapped_column(Integer)
    saved_at: Mapped[datetime] = mapped_column(UtcDateTime)
    __table_args__ = (CheckConstraint("seq >= 1", name="ck_answers_seq"), STRICT)


class OutboxItem(Base):
    """Sealed results waiting for the distributor's signed receipt. Never deleted before that."""

    __tablename__ = "outbox"
    results_id: Mapped[str] = mapped_column(Text, primary_key=True)
    package_id: Mapped[str] = mapped_column(Text)
    wave: Mapped[int] = mapped_column(Integer)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    sha256: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(UtcDateTime)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    receipt: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    acknowledged_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    __table_args__ = (
        UniqueConstraint("package_id", "wave", name="uq_outbox_wave"),
        ForeignKeyConstraint(
            ["package_id", "wave"], ["waves.package_id", "waves.number"], ondelete="RESTRICT"
        ),
        STRICT,
    )


class Event(Base):
    """The master's own log, summarised into the results file."""

    __tablename__ = "events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(UtcDateTime)
    kind: Mapped[str] = mapped_column(Text)
    package_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    wave: Mapped[int | None] = mapped_column(Integer, nullable=True)
    detail: Mapped[dict[str, Any]] = mapped_column(JsonText, default=dict)
    __table_args__ = (Index("ix_events_wave", "package_id", "wave"), STRICT)


class Pc(Base):
    """The lab's PCs, known by address. A PC on the lab network shows up as pending; the
    proctor or IT approves it with a seat number. No hand-edited file."""

    __tablename__ = "pcs"
    address: Mapped[str] = mapped_column(Text, primary_key=True)
    seat: Mapped[int | None] = mapped_column(Integer, nullable=True, unique=True)
    status: Mapped[PcStatus] = mapped_column(EnumText(PcStatus))
    first_seen: Mapped[datetime] = mapped_column(UtcDateTime)
    changed_at: Mapped[datetime] = mapped_column(UtcDateTime)
    __table_args__ = (
        CheckConstraint(_in("status", PcStatus), name="ck_pcs_status"),
        CheckConstraint("seat IS NULL OR seat >= 1", name="ck_pcs_seat"),
        CheckConstraint("status <> 'active' OR seat IS NOT NULL", name="ck_pcs_active_has_seat"),
        STRICT,
    )


class Image(Base):
    """Pictures used by students' papers, stored at Start so a restart never loses them."""

    __tablename__ = "images"
    sha256: Mapped[str] = mapped_column(Text, primary_key=True)
    media_type: Mapped[str] = mapped_column(Text)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    __table_args__ = (
        CheckConstraint(
            "media_type IN ('image/png', 'image/jpeg', 'image/webp')", name="ck_images_type"
        ),
        STRICT,
    )
