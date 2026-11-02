"""Repositories: the only code that issues database queries.

Transactions are owned by the controllers (`async with session.begin()`); repository methods
run inside whatever transaction the caller opened.
"""

import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, delete, func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from distributor.enums import (
    AuditAction,
    ExamStatus,
    PackageStatus,
    RecipeStatus,
    UploadStatus,
    UserRole,
)
from distributor.models import tables as t


async def end_read(session: AsyncSession) -> None:
    """End the implicit transaction a read opened, and detach what it loaded.

    Not `rollback()`: that expires every loaded object, and touching one afterwards would
    lazy-load inside async code (MissingGreenlet). Sessions use expire_on_commit=False, so a
    commit of a read-only transaction just releases the connection. Detaching (`expunge_all`)
    keeps read results immune to a later failed write in the same request, whose rollback
    would otherwise expire them too. Writes always re-fetch the rows they change, with a lock.
    """
    await session.commit()
    session.expunge_all()


class _Repo:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session


class AuditRepo(_Repo):
    async def record(self, actor: str, action: AuditAction, **details: Any) -> None:
        self.session.add(t.AuditEntry(actor=actor, action=action, details=details))

    async def latest(self, limit: int = 50) -> list[t.AuditEntry]:
        stmt = select(t.AuditEntry).order_by(t.AuditEntry.id.desc()).limit(limit)
        return list((await self.session.scalars(stmt)).all())

    async def page(self, before_id: int | None, limit: int) -> list[t.AuditEntry]:
        """Newest first, keyset-paginated by id."""
        stmt = select(t.AuditEntry).order_by(t.AuditEntry.id.desc()).limit(limit)
        if before_id is not None:
            stmt = stmt.where(t.AuditEntry.id < before_id)
        return list((await self.session.scalars(stmt)).all())


class UserRepo(_Repo):
    async def by_username(self, username: str) -> t.User | None:
        return await self.session.scalar(select(t.User).where(t.User.username == username.lower()))

    async def by_id(self, user_id: uuid.UUID) -> t.User | None:
        return await self.session.get(t.User, user_id)

    async def list_with_subjects(self) -> list[tuple[t.User, list[str]]]:
        users = list((await self.session.scalars(select(t.User).order_by(t.User.username))).all())
        rows = await self.session.execute(
            select(t.SubjectOwner.user_id, t.Subject.code)
            .join(t.Subject, t.Subject.id == t.SubjectOwner.subject_id)
            .order_by(t.Subject.code)
        )
        codes: dict[uuid.UUID, list[str]] = {}
        for user_id, code in rows.all():
            codes.setdefault(user_id, []).append(code)
        return [(u, codes.get(u.id, [])) for u in users]

    async def count_by_role(self) -> dict[str, int]:
        rows = await self.session.execute(
            select(t.User.role, func.count()).where(t.User.is_active).group_by(t.User.role)
        )
        return {role.value: n for role, n in rows.all()}

    async def create(
        self, username: str, display_name: str, password_hash: str, role: UserRole
    ) -> t.User:
        user = t.User(
            username=username.lower(),
            display_name=display_name,
            password_hash=password_hash,
            role=role,
        )
        self.session.add(user)
        await self.session.flush()
        return user


class SessionRepo(_Repo):
    async def create(
        self, user_id: uuid.UUID, token_hash: str, csrf: str, expires_at: datetime
    ) -> t.Session:
        row = t.Session(
            user_id=user_id, token_hash=token_hash, csrf_token=csrf, expires_at=expires_at
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def active(self, token_hash: str, now: datetime) -> tuple[t.Session, t.User] | None:
        stmt = (
            select(t.Session, t.User)
            .join(t.User, t.User.id == t.Session.user_id)
            .where(t.Session.token_hash == token_hash, t.Session.expires_at > now, t.User.is_active)
        )
        row = (await self.session.execute(stmt)).first()
        return (row[0], row[1]) if row else None

    async def by_id(self, session_id: uuid.UUID, now: datetime) -> tuple[t.Session, t.User] | None:
        """The session a token names, if it hasn't ended and its user still has access."""
        stmt = (
            select(t.Session, t.User)
            .join(t.User, t.User.id == t.Session.user_id)
            .where(t.Session.id == session_id, t.Session.expires_at > now, t.User.is_active)
        )
        row = (await self.session.execute(stmt)).first()
        return (row[0], row[1]) if row else None

    async def by_previous_hash(self, token_hash: str) -> t.Session | None:
        return await self.session.scalar(
            select(t.Session).where(t.Session.previous_token_hash == token_hash)
        )

    async def delete(self, session_id: uuid.UUID) -> None:
        await self.session.execute(delete(t.Session).where(t.Session.id == session_id))

    async def confirm(self, session_id: uuid.UUID, at: datetime) -> None:
        await self.session.execute(
            update(t.Session).where(t.Session.id == session_id).values(confirmed_at=at)
        )

    async def delete_for_user(self, user_id: uuid.UUID) -> None:
        """Sign a user out everywhere (deactivated, or password reset)."""
        await self.session.execute(delete(t.Session).where(t.Session.user_id == user_id))

    async def delete_expired(self, now: datetime) -> None:
        await self.session.execute(delete(t.Session).where(t.Session.expires_at <= now))


class ProctorRepo(_Repo):
    async def labs_by_user(self) -> dict[uuid.UUID, list[str]]:
        rows = await self.session.execute(
            select(t.ProctorLab.user_id, t.ProctorLab.lab_id).order_by(t.ProctorLab.lab_id)
        )
        out: dict[uuid.UUID, list[str]] = {}
        for user_id, lab_id in rows.all():
            out.setdefault(user_id, []).append(lab_id)
        return out

    async def set_labs(self, user_id: uuid.UUID, lab_ids: Sequence[str]) -> None:
        """Replace the assignments (inside the caller's transaction, so all or nothing)."""
        await self.session.execute(delete(t.ProctorLab).where(t.ProctorLab.user_id == user_id))
        self.session.add_all(t.ProctorLab(user_id=user_id, lab_id=lab) for lab in set(lab_ids))
        await self.session.flush()

    async def for_lab(self, lab_id: str) -> list[t.User]:
        """Active proctors assigned to this lab."""
        stmt = (
            select(t.User)
            .join(t.ProctorLab, t.ProctorLab.user_id == t.User.id)
            .where(
                t.ProctorLab.lab_id == lab_id,
                t.User.role == UserRole.PROCTOR,
                t.User.is_active,
            )
            .order_by(t.User.username)
        )
        return list((await self.session.scalars(stmt)).all())


class LoginFailureRepo(_Repo):
    async def record(self, username: str, ip: str) -> None:
        self.session.add(t.LoginFailure(username=username.lower(), ip=ip))

    async def count_since(self, username: str, ip: str, since: datetime) -> tuple[int, int]:
        by_user = await self.session.scalar(
            select(func.count()).where(
                t.LoginFailure.username == username.lower(), t.LoginFailure.at >= since
            )
        )
        by_ip = await self.session.scalar(
            select(func.count()).where(t.LoginFailure.ip == ip, t.LoginFailure.at >= since)
        )
        return int(by_user or 0), int(by_ip or 0)

    async def total_since(self, since: datetime) -> int:
        count = await self.session.scalar(
            select(func.count()).select_from(t.LoginFailure).where(t.LoginFailure.at >= since)
        )
        return int(count or 0)


class SubjectRepo(_Repo):
    async def create(self, code: str, title: str, chapters: Sequence[int]) -> t.Subject:
        subject = t.Subject(code=code, title=title, chapters=sorted(set(chapters)))
        self.session.add(subject)
        await self.session.flush()
        return subject

    async def by_code(self, code: str) -> t.Subject | None:
        return await self.session.scalar(select(t.Subject).where(t.Subject.code == code))

    async def remove_all_owned_by(self, user_id: uuid.UUID) -> list[str]:
        """Take a person off every subject; returns the subject codes they owned."""
        codes = list(
            (
                await self.session.scalars(
                    select(t.Subject.code)
                    .join(t.SubjectOwner, t.SubjectOwner.subject_id == t.Subject.id)
                    .where(t.SubjectOwner.user_id == user_id)
                )
            ).all()
        )
        await self.session.execute(delete(t.SubjectOwner).where(t.SubjectOwner.user_id == user_id))
        return codes

    async def owned_by(self, code: str, user_id: uuid.UUID) -> t.Subject | None:
        stmt = (
            select(t.Subject)
            .join(t.SubjectOwner, t.SubjectOwner.subject_id == t.Subject.id)
            .where(t.Subject.code == code, t.SubjectOwner.user_id == user_id)
        )
        return await self.session.scalar(stmt)

    async def list_owned(self, user_id: uuid.UUID) -> list[t.Subject]:
        stmt = (
            select(t.Subject)
            .join(t.SubjectOwner, t.SubjectOwner.subject_id == t.Subject.id)
            .where(t.SubjectOwner.user_id == user_id)
            .order_by(t.Subject.code)
        )
        return list((await self.session.scalars(stmt)).all())

    async def summaries(self, user_id: uuid.UUID) -> list[tuple[t.Subject, int, int, int, int]]:
        """Each owned subject with: current questions, pending uploads, approved recipes, draft
        recipes."""
        questions = (
            select(func.count())
            .where(t.Question.subject_id == t.Subject.id, t.Question.is_current)
            .scalar_subquery()
        )
        pending = (
            select(func.count())
            .where(t.Upload.subject_id == t.Subject.id, t.Upload.status == UploadStatus.PENDING)
            .scalar_subquery()
        )
        recipes = (
            select(func.count())
            .where(t.Recipe.subject_id == t.Subject.id, t.Recipe.status == RecipeStatus.APPROVED)
            .scalar_subquery()
        )
        drafts = (
            select(func.count())
            .where(t.Recipe.subject_id == t.Subject.id, t.Recipe.status == RecipeStatus.DRAFT)
            .scalar_subquery()
        )
        stmt = (
            select(t.Subject, questions, pending, recipes, drafts)
            .join(t.SubjectOwner, t.SubjectOwner.subject_id == t.Subject.id)
            .where(t.SubjectOwner.user_id == user_id)
            .order_by(t.Subject.code)
        )
        return [tuple(r) for r in (await self.session.execute(stmt)).all()]  # type: ignore[misc]

    async def list_with_owners(self) -> list[tuple[t.Subject, list[t.User], int]]:
        subjects = list(
            (await self.session.scalars(select(t.Subject).order_by(t.Subject.code))).all()
        )
        owners = await self.session.execute(
            select(t.SubjectOwner.subject_id, t.User)
            .join(t.User, t.User.id == t.SubjectOwner.user_id)
            .order_by(t.User.username)
        )
        by_subject: dict[uuid.UUID, list[t.User]] = {}
        for subject_id, user in owners.all():
            by_subject.setdefault(subject_id, []).append(user)
        counts = dict(
            (
                await self.session.execute(
                    select(t.Question.subject_id, func.count())
                    .where(t.Question.is_current)
                    .group_by(t.Question.subject_id)
                )
            ).all()
        )
        return [(s, by_subject.get(s.id, []), counts.get(s.id, 0)) for s in subjects]

    async def remove_owner(self, subject_id: uuid.UUID, user_id: uuid.UUID) -> int:
        result = await self.session.execute(
            delete(t.SubjectOwner).where(
                t.SubjectOwner.subject_id == subject_id, t.SubjectOwner.user_id == user_id
            )
        )
        return result.rowcount or 0

    async def add_owner(self, subject_id: uuid.UUID, user_id: uuid.UUID) -> None:
        await self.session.execute(
            pg_insert(t.SubjectOwner)
            .values(subject_id=subject_id, user_id=user_id)
            .on_conflict_do_nothing()
        )


class ImageRepo(_Repo):
    async def store(
        self, sha256: str, media_type: str, width: int, height: int, data: bytes
    ) -> None:
        await self.session.execute(
            pg_insert(t.Image)
            .values(sha256=sha256, media_type=media_type, width=width, height=height, data=data)
            .on_conflict_do_nothing(index_elements=["sha256"])
        )

    async def get_many(self, hashes: Sequence[str]) -> list[t.Image]:
        if not hashes:
            return []
        stmt = select(t.Image).where(t.Image.sha256.in_(set(hashes)))
        return list((await self.session.scalars(stmt)).all())

    async def get(self, sha256: str) -> t.Image | None:
        return await self.session.get(t.Image, sha256)

    async def used_by_subject(self, sha256: str, subject_id: uuid.UUID) -> bool:
        in_bank = await self.session.scalar(
            select(func.count()).where(
                t.Question.subject_id == subject_id, t.Question.image_sha256 == sha256
            )
        )
        if in_bank:
            return True
        uploads = await self.session.scalars(
            select(t.Upload.image_names).where(t.Upload.subject_id == subject_id)
        )
        return any(sha256 in names.values() for names in uploads)


class UploadRepo(_Repo):
    async def pending_with_hash(self, subject_id: uuid.UUID, content_hash: str) -> t.Upload | None:
        stmt = select(t.Upload).where(
            t.Upload.subject_id == subject_id,
            t.Upload.content_hash == content_hash,
            t.Upload.status == UploadStatus.PENDING,
        )
        return await self.session.scalar(stmt)

    async def create(self, **fields: Any) -> t.Upload:
        upload = t.Upload(status=UploadStatus.PENDING, **fields)
        self.session.add(upload)
        await self.session.flush()
        return upload

    async def get_for_subject(
        self, upload_id: uuid.UUID, subject_id: uuid.UUID, *, lock: bool = False
    ) -> t.Upload | None:
        stmt = select(t.Upload).where(t.Upload.id == upload_id, t.Upload.subject_id == subject_id)
        if lock:
            stmt = stmt.with_for_update()
        return await self.session.scalar(stmt)

    async def list_for_subject(self, subject_id: uuid.UUID, limit: int = 20) -> list[t.Upload]:
        stmt = (
            select(t.Upload)
            .where(t.Upload.subject_id == subject_id)
            .order_by(t.Upload.created_at.desc())
            .limit(limit)
        )
        return list((await self.session.scalars(stmt)).all())


class QuestionRepo(_Repo):
    async def current_for_ids(
        self, subject_id: uuid.UUID, ids: Sequence[str], *, lock: bool = False
    ) -> dict[str, t.Question]:
        if not ids:
            return {}
        stmt = select(t.Question).where(
            t.Question.subject_id == subject_id, t.Question.is_current, t.Question.id.in_(set(ids))
        )
        if lock:
            stmt = stmt.with_for_update()
        return {q.id: q for q in (await self.session.scalars(stmt)).all()}

    async def ids_in_other_subjects(self, subject_id: uuid.UUID, ids: Sequence[str]) -> set[str]:
        if not ids:
            return set()
        stmt = select(t.Question.id).where(
            t.Question.subject_id != subject_id, t.Question.id.in_(set(ids))
        )
        return set((await self.session.scalars(stmt)).all())

    async def retire_current(self, question_id: str) -> None:
        await self.session.execute(
            update(t.Question)
            .where(t.Question.id == question_id, t.Question.is_current)
            .values(is_current=False)
        )
        await self.session.flush()

    async def add(self, **fields: Any) -> None:
        self.session.add(t.Question(is_current=True, **fields))
        await self.session.flush()

    async def by_refs(self, refs: set[tuple[str, int]]) -> list[t.Question]:
        """Exact question versions (current or not): results are graded against what was shown."""
        if not refs:
            return []
        stmt = select(t.Question).where(tuple_(t.Question.id, t.Question.version).in_(refs))
        return list((await self.session.scalars(stmt)).all())

    async def current_bank(self, subject_id: uuid.UUID) -> list[t.Question]:
        stmt = (
            select(t.Question)
            .where(t.Question.subject_id == subject_id, t.Question.is_current)
            .order_by(t.Question.type, t.Question.chapter, t.Question.id)
        )
        return list((await self.session.scalars(stmt)).all())

    async def page(
        self, subject_id: uuid.UUID, after_id: str = "", limit: int = 50
    ) -> list[t.Question]:
        stmt = (
            select(t.Question)
            .where(
                t.Question.subject_id == subject_id, t.Question.is_current, t.Question.id > after_id
            )
            .order_by(t.Question.id)
            .limit(limit)
        )
        return list((await self.session.scalars(stmt)).all())

    async def stats(self, subject_id: uuid.UUID) -> list[tuple[str, int, str, int]]:
        stmt = (
            select(t.Question.type, t.Question.chapter, t.Question.difficulty, func.count())
            .where(t.Question.subject_id == subject_id, t.Question.is_current)
            .group_by(t.Question.type, t.Question.chapter, t.Question.difficulty)
            .order_by(t.Question.type, t.Question.chapter, t.Question.difficulty)
        )
        return [(r[0], r[1], r[2], r[3]) for r in (await self.session.execute(stmt)).all()]


class RecipeRepo(_Repo):
    async def create(self, **fields: Any) -> t.Recipe:
        recipe = t.Recipe(status=RecipeStatus.DRAFT, **fields)
        self.session.add(recipe)
        await self.session.flush()
        return recipe

    async def get_for_subject(
        self, recipe_id: uuid.UUID, subject_id: uuid.UUID, *, lock: bool = False
    ) -> t.Recipe | None:
        stmt = select(t.Recipe).where(t.Recipe.id == recipe_id, t.Recipe.subject_id == subject_id)
        if lock:
            stmt = stmt.with_for_update()
        return await self.session.scalar(stmt)

    async def by_name(self, subject_id: uuid.UUID, name: str) -> t.Recipe | None:
        stmt = select(t.Recipe).where(t.Recipe.subject_id == subject_id, t.Recipe.name == name)
        return await self.session.scalar(stmt)

    async def list_for_subject(self, subject_id: uuid.UUID) -> list[t.Recipe]:
        stmt = select(t.Recipe).where(t.Recipe.subject_id == subject_id).order_by(t.Recipe.name)
        return list((await self.session.scalars(stmt)).all())


class LabRepo(_Repo):
    async def upsert(self, lab_id: str, name: str, seat_count: int, location: str = "") -> None:
        values = {"name": name, "seat_count": seat_count, "location": location}
        stmt = pg_insert(t.Lab).values(id=lab_id, **values)
        await self.session.execute(stmt.on_conflict_do_update(index_elements=["id"], set_=values))

    async def get(self, lab_id: str) -> t.Lab | None:
        return await self.session.get(t.Lab, lab_id)

    async def touch_contact(self, lab_id: str, now: datetime) -> None:
        await self.session.execute(
            update(t.Lab).where(t.Lab.id == lab_id).values(last_contact_at=now)
        )

    async def active_enrollment(self, lab_id: str) -> t.LabEnrollment | None:
        stmt = select(t.LabEnrollment).where(
            t.LabEnrollment.lab_id == lab_id, t.LabEnrollment.revoked_at.is_(None)
        )
        return await self.session.scalar(stmt)

    async def enroll(self, lab_id: str, signing_public: bytes, encryption_public: bytes) -> None:
        self.session.add(
            t.LabEnrollment(
                lab_id=lab_id, signing_public=signing_public, encryption_public=encryption_public
            )
        )
        await self.session.flush()

    async def revoke(self, lab_id: str, now: datetime) -> int:
        result = await self.session.execute(
            update(t.LabEnrollment)
            .where(t.LabEnrollment.lab_id == lab_id, t.LabEnrollment.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        return result.rowcount or 0

    async def usable(self, lab_id: str) -> t.Lab | None:
        """The lab, unless it doesn't exist or was removed."""
        lab = await self.get(lab_id)
        return lab if lab is not None and lab.removed_at is None else None

    async def active_exams(self, lab_id: str) -> list[str]:
        """Exams still in use (not archived or cancelled) that include this lab."""
        stmt = (
            select(t.Exam.id)
            .join(t.ExamLab, t.ExamLab.exam_id == t.Exam.id)
            .where(
                t.ExamLab.lab_id == lab_id,
                t.Exam.archived_at.is_(None),
                t.Exam.status != ExamStatus.CANCELLED,
            )
            .order_by(t.Exam.id)
        )
        return list((await self.session.scalars(stmt)).all())

    async def has_history(self, lab_id: str) -> bool:
        """Any exam or results ever mention this lab."""
        in_exam = select(t.ExamLab.lab_id).where(t.ExamLab.lab_id == lab_id).limit(1)
        results = select(t.ResultsFile.lab_id).where(t.ResultsFile.lab_id == lab_id).limit(1)
        return (await self.session.scalar(in_exam)) is not None or (
            await self.session.scalar(results)
        ) is not None

    async def delete(self, lab: t.Lab) -> None:
        await self.session.delete(lab)
        await self.session.flush()

    async def list_all(self) -> list[tuple[t.Lab, t.LabEnrollment | None]]:
        stmt = (
            select(t.Lab, t.LabEnrollment)
            .outerjoin(
                t.LabEnrollment,
                (t.LabEnrollment.lab_id == t.Lab.id) & t.LabEnrollment.revoked_at.is_(None),
            )
            .order_by(t.Lab.id)
        )
        return [(r[0], r[1]) for r in (await self.session.execute(stmt)).all()]


class NonceRepo(_Repo):
    async def claim(self, lab_id: str, nonce: str) -> bool:
        """True the first time a nonce is seen; False on a replay (the primary key decides)."""
        result = await self.session.execute(
            pg_insert(t.SyncNonce)
            .values(lab_id=lab_id, nonce=nonce)
            .on_conflict_do_nothing()
            .returning(t.SyncNonce.nonce)
        )
        return result.first() is not None

    async def count_since(self, lab_id: str, since: datetime) -> int:
        count = await self.session.scalar(
            select(func.count()).where(t.SyncNonce.lab_id == lab_id, t.SyncNonce.seen_at >= since)
        )
        return int(count or 0)

    async def prune(self, older_than: datetime) -> None:
        await self.session.execute(delete(t.SyncNonce).where(t.SyncNonce.seen_at < older_than))


class ExamRepo(_Repo):
    async def calendar_waves(
        self, since: datetime, until: datetime
    ) -> list[tuple[t.ExamWave, t.Exam, bool]]:
        """Waves planned in [since, until) (or, without a time, of exams opening then), of exams
        neither cancelled nor archived, each with whether its results arrived."""
        received = (
            select(t.ResultsFile.results_id)
            .where(
                t.ResultsFile.exam_id == t.ExamWave.exam_id,
                t.ResultsFile.lab_id == t.ExamWave.lab_id,
                t.ResultsFile.wave == t.ExamWave.number,
            )
            .exists()
        )
        stmt = (
            select(t.ExamWave, t.Exam, received)
            .join(t.Exam, t.Exam.id == t.ExamWave.exam_id)
            .where(
                t.Exam.status != ExamStatus.CANCELLED,
                t.Exam.archived_at.is_(None),
                or_(
                    and_(t.ExamWave.scheduled_start >= since, t.ExamWave.scheduled_start < until),
                    and_(
                        t.ExamWave.scheduled_start.is_(None),
                        t.Exam.valid_from >= since,
                        t.Exam.valid_from < until,
                    ),
                ),
            )
            .order_by(t.ExamWave.scheduled_start, t.ExamWave.lab_id, t.ExamWave.number)
        )
        return [(w, e, bool(r)) for w, e, r in (await self.session.execute(stmt)).all()]

    async def list_with_subjects(self, *, archived: bool = False) -> list[tuple[t.Exam, str, str]]:
        """Active exams, or (archived=True) only the archived ones."""
        stmt = (
            select(t.Exam, t.Subject.code, t.Recipe.name)
            .join(t.Subject, t.Subject.id == t.Exam.subject_id)
            .join(t.Recipe, t.Recipe.id == t.Exam.recipe_id)
            .where(t.Exam.archived_at.is_not(None) if archived else t.Exam.archived_at.is_(None))
            .order_by(t.Exam.valid_from.desc())
        )
        return [(r[0], r[1], r[2]) for r in (await self.session.execute(stmt)).all()]

    async def lab_summaries(self, exam_id: str) -> list[tuple[str, int, int]]:
        """(lab_id, students, waves) for every lab of the exam."""
        students = (
            select(func.count())
            .where(t.RosterEntry.exam_id == exam_id, t.RosterEntry.lab_id == t.ExamLab.lab_id)
            .scalar_subquery()
        )
        waves = (
            select(func.count())
            .where(t.ExamWave.exam_id == exam_id, t.ExamWave.lab_id == t.ExamLab.lab_id)
            .scalar_subquery()
        )
        stmt = (
            select(t.ExamLab.lab_id, students, waves)
            .where(t.ExamLab.exam_id == exam_id)
            .order_by(t.ExamLab.lab_id)
        )
        return [(r[0], r[1], r[2]) for r in (await self.session.execute(stmt)).all()]

    async def schedule_facts(
        self, exam_ids: list[str]
    ) -> dict[str, tuple[int, int, datetime | None, list[str]]]:
        """Per exam: (waves, results files received, first planned wave start, lab IDs)."""
        if not exam_ids:
            return {}
        waves = dict(
            (
                await self.session.execute(
                    select(t.ExamWave.exam_id, func.count())
                    .where(t.ExamWave.exam_id.in_(exam_ids))
                    .group_by(t.ExamWave.exam_id)
                )
            ).all()
        )
        firsts = dict(
            (
                await self.session.execute(
                    select(t.ExamWave.exam_id, func.min(t.ExamWave.scheduled_start))
                    .where(t.ExamWave.exam_id.in_(exam_ids))
                    .group_by(t.ExamWave.exam_id)
                )
            ).all()
        )
        results = dict(
            (
                await self.session.execute(
                    select(t.ResultsFile.exam_id, func.count())
                    .where(t.ResultsFile.exam_id.in_(exam_ids))
                    .group_by(t.ResultsFile.exam_id)
                )
            ).all()
        )
        labs: dict[str, list[str]] = {}
        for exam_id, lab_id in (
            await self.session.execute(
                select(t.ExamLab.exam_id, t.ExamLab.lab_id)
                .where(t.ExamLab.exam_id.in_(exam_ids))
                .order_by(t.ExamLab.lab_id)
            )
        ).all():
            labs.setdefault(exam_id, []).append(lab_id)
        return {
            e: (waves.get(e, 0), results.get(e, 0), firsts.get(e), labs.get(e, []))
            for e in exam_ids
        }

    async def count_by_status(self) -> dict[str, int]:
        rows = await self.session.execute(
            select(t.Exam.status, func.count()).group_by(t.Exam.status)
        )
        return {status.value: n for status, n in rows.all()}

    async def get(self, exam_id: str, *, lock: bool = False) -> t.Exam | None:
        stmt = select(t.Exam).where(t.Exam.id == exam_id)
        if lock:
            stmt = stmt.with_for_update()
        return await self.session.scalar(stmt)

    async def create(self, **fields: Any) -> t.Exam:
        exam = t.Exam(**fields)
        self.session.add(exam)
        await self.session.flush()
        return exam

    async def add_lab(self, exam_id: str, lab_id: str) -> None:
        await self.session.execute(
            pg_insert(t.ExamLab).values(exam_id=exam_id, lab_id=lab_id).on_conflict_do_nothing()
        )

    async def question_ids_used(self, exam_id: str) -> set[str]:
        """Every question (any version) that went into any of the exam's packages."""
        stmt = (
            select(t.PackageQuestion.question_id)
            .join(t.Package, t.Package.id == t.PackageQuestion.package_id)
            .where(t.Package.exam_id == exam_id)
            .distinct()
        )
        return set((await self.session.scalars(stmt)).all())

    async def credentials(self, exam_id: str, lab_id: str) -> dict[str, tuple[str, str | None]]:
        """student_id -> (password hash, generated password) on a lab's current roster."""
        rows = await self.roster(exam_id, lab_id)
        return {r.student_id: (r.password_hash, r.exam_password) for r in rows if r.password_hash}

    async def remove_lab(self, exam_id: str, lab_id: str) -> None:
        """Its waves, roster, wave codes and packages go with it (ON DELETE CASCADE)."""
        await self.session.execute(
            delete(t.ExamLab).where(t.ExamLab.exam_id == exam_id, t.ExamLab.lab_id == lab_id)
        )

    async def lab_ids(self, exam_id: str) -> list[str]:
        stmt = (
            select(t.ExamLab.lab_id).where(t.ExamLab.exam_id == exam_id).order_by(t.ExamLab.lab_id)
        )
        return list((await self.session.scalars(stmt)).all())

    async def replace_roster(
        self,
        exam_id: str,
        lab_id: str,
        waves: Sequence[tuple[int, str]],
        entries: Sequence[tuple[str, str, int]],
        credentials: dict[str, tuple[str, str | None]] | None = None,
        starts: dict[int, datetime] | None = None,
    ) -> None:
        """Atomic inside the caller's transaction: old waves and roster go, new ones arrive. A
        wave keeps its code and times unless new times are given."""
        await self.session.execute(
            delete(t.RosterEntry).where(
                t.RosterEntry.exam_id == exam_id, t.RosterEntry.lab_id == lab_id
            )
        )
        existing = {
            w.number: (w.wave_code, w.scheduled_start, w.cutoff)
            for w in (
                await self.session.scalars(
                    select(t.ExamWave).where(
                        t.ExamWave.exam_id == exam_id, t.ExamWave.lab_id == lab_id
                    )
                )
            ).all()
        }
        await self.session.execute(
            delete(t.ExamWave).where(t.ExamWave.exam_id == exam_id, t.ExamWave.lab_id == lab_id)
        )
        for number, new_code in waves:  # keep a code already handed out for the same wave
            code, start, cutoff = existing.get(number, (new_code, None, None))
            self.session.add(
                t.ExamWave(
                    exam_id=exam_id,
                    lab_id=lab_id,
                    number=number,
                    wave_code=code,
                    scheduled_start=starts.get(number) if starts is not None else start,
                    cutoff=cutoff,
                )
            )
        await self.session.flush()
        for start in range(0, len(entries), 500):
            self.session.add_all(
                t.RosterEntry(
                    exam_id=exam_id,
                    lab_id=lab_id,
                    student_id=s,
                    name=n,
                    wave=w,
                    password_hash=(credentials or {}).get(s, (None, None))[0],
                    exam_password=(credentials or {}).get(s, (None, None))[1],
                )
                for s, n, w in entries[start : start + 500]
            )
            await self.session.flush()

    async def students_in_other_labs(
        self, exam_id: str, lab_id: str, student_ids: Sequence[str]
    ) -> set[str]:
        if not student_ids:
            return set()
        stmt = select(t.RosterEntry.student_id).where(
            t.RosterEntry.exam_id == exam_id,
            t.RosterEntry.lab_id != lab_id,
            t.RosterEntry.student_id.in_(set(student_ids)),
        )
        return set((await self.session.scalars(stmt)).all())

    async def scheduled_in_lab(self, lab_id: str) -> list[tuple[str, datetime, int]]:
        """(exam, wave start, duration seconds) for timed waves of exams still in use in a lab."""
        stmt = (
            select(t.ExamWave.exam_id, t.ExamWave.scheduled_start, t.Exam.duration_seconds)
            .join(t.Exam, t.Exam.id == t.ExamWave.exam_id)
            .where(
                t.ExamWave.lab_id == lab_id,
                t.ExamWave.scheduled_start.is_not(None),
                t.Exam.archived_at.is_(None),
                t.Exam.status != ExamStatus.CANCELLED,
            )
        )
        return [(r[0], r[1], r[2]) for r in (await self.session.execute(stmt)).all()]

    async def waves(self, exam_id: str, lab_id: str) -> list[t.ExamWave]:
        stmt = (
            select(t.ExamWave)
            .where(t.ExamWave.exam_id == exam_id, t.ExamWave.lab_id == lab_id)
            .order_by(t.ExamWave.number)
        )
        return list((await self.session.scalars(stmt)).all())

    async def all_waves(self, exam_id: str) -> list[t.ExamWave]:
        stmt = (
            select(t.ExamWave)
            .where(t.ExamWave.exam_id == exam_id)
            .order_by(t.ExamWave.lab_id, t.ExamWave.number)
        )
        return list((await self.session.scalars(stmt)).all())

    async def full_roster(self, exam_id: str) -> list[t.RosterEntry]:
        stmt = (
            select(t.RosterEntry)
            .where(t.RosterEntry.exam_id == exam_id)
            .order_by(t.RosterEntry.student_id)
        )
        return list((await self.session.scalars(stmt)).all())

    async def visible_to(
        self, user_id: uuid.UUID, *, everything: bool, archived: bool = False
    ) -> list[tuple[t.Exam, str]]:
        """(exam, subject code): every exam for a coordinator, own subjects' exams for a doctor;
        active exams, or (archived=True) only the archived ones."""
        stmt = (
            select(t.Exam, t.Subject.code)
            .join(t.Subject, t.Subject.id == t.Exam.subject_id)
            .where(t.Exam.archived_at.is_not(None) if archived else t.Exam.archived_at.is_(None))
            .order_by(t.Exam.valid_from.desc())
        )
        if not everything:
            stmt = stmt.join(t.SubjectOwner, t.SubjectOwner.subject_id == t.Subject.id).where(
                t.SubjectOwner.user_id == user_id
            )
        return [(r[0], r[1]) for r in (await self.session.execute(stmt)).all()]

    async def roster(self, exam_id: str, lab_id: str) -> list[t.RosterEntry]:
        stmt = (
            select(t.RosterEntry)
            .where(t.RosterEntry.exam_id == exam_id, t.RosterEntry.lab_id == lab_id)
            .order_by(t.RosterEntry.wave, t.RosterEntry.student_id)
        )
        return list((await self.session.scalars(stmt)).all())


class PackageRepo(_Repo):
    async def supersede_current(self, exam_id: str, lab_id: str) -> None:
        await self.session.execute(
            update(t.Package)
            .where(
                t.Package.exam_id == exam_id,
                t.Package.lab_id == lab_id,
                t.Package.status != PackageStatus.SUPERSEDED,
            )
            .values(status=PackageStatus.SUPERSEDED)
        )
        await self.session.flush()

    async def add(self, **fields: Any) -> None:
        """A built package, and a link to every question version in its pool (which keeps those
        versions from being deleted while the package exists)."""
        package = t.Package(status=PackageStatus.BUILT, **fields)
        self.session.add(package)
        await self.session.flush()
        self.session.add_all(
            t.PackageQuestion(package_id=package.id, question_id=qid, version=version)
            for qid, version in {(q, v) for q, v in package.question_refs}
        )
        await self.session.flush()

    async def current_for_exam(self, exam_id: str) -> list[t.Package]:
        stmt = (
            select(t.Package)
            .where(t.Package.exam_id == exam_id, t.Package.status != PackageStatus.SUPERSEDED)
            .order_by(t.Package.lab_id)
        )
        return list((await self.session.scalars(stmt)).all())

    async def publish_exam(self, exam_id: str) -> int:
        result = await self.session.execute(
            update(t.Package)
            .where(t.Package.exam_id == exam_id, t.Package.status == PackageStatus.BUILT)
            .values(status=PackageStatus.PUBLISHED)
        )
        return result.rowcount or 0

    async def published_for_lab(self, lab_id: str, now: datetime) -> list[t.Package]:
        stmt = (
            select(t.Package)
            .where(
                t.Package.lab_id == lab_id,
                t.Package.status == PackageStatus.PUBLISHED,
                t.Package.valid_until > now,
            )
            .order_by(t.Package.built_at)
        )
        return list((await self.session.scalars(stmt)).all())

    async def published_by_id(self, package_id: str, lab_id: str) -> t.Package | None:
        stmt = select(t.Package).where(
            t.Package.id == package_id,
            t.Package.lab_id == lab_id,
            t.Package.status == PackageStatus.PUBLISHED,
        )
        return await self.session.scalar(stmt)


def window_start(now: datetime, minutes: int) -> datetime:
    return now - timedelta(minutes=minutes)


class ResultsRepo(_Repo):
    async def progress(self, exam_ids: Sequence[str]) -> dict[str, tuple[int, int]]:
        """exam_id -> (waves received, waves with students on the roster)."""
        if not exam_ids:
            return {}
        waves = (
            select(t.RosterEntry.exam_id, t.RosterEntry.lab_id, t.RosterEntry.wave)
            .where(t.RosterEntry.exam_id.in_(exam_ids))
            .distinct()
            .subquery()
        )
        expected_stmt = select(waves.c.exam_id, func.count()).group_by(waves.c.exam_id)
        received_stmt = (
            select(t.ResultsFile.exam_id, func.count())
            .where(t.ResultsFile.exam_id.in_(exam_ids))
            .group_by(t.ResultsFile.exam_id)
        )
        expected = {exam: n for exam, n in (await self.session.execute(expected_stmt)).all()}
        received = {exam: n for exam, n in (await self.session.execute(received_stmt)).all()}
        return {e: (received.get(e, 0), expected.get(e, 0)) for e in exam_ids}

    async def latest(self, limit: int = 20) -> list[t.ResultsFile]:
        stmt = select(t.ResultsFile).order_by(t.ResultsFile.received_at.desc()).limit(limit)
        return list((await self.session.scalars(stmt)).all())

    async def for_exam(self, exam_id: str) -> list[t.ResultsFile]:
        stmt = (
            select(t.ResultsFile)
            .where(t.ResultsFile.exam_id == exam_id)
            .order_by(t.ResultsFile.lab_id, t.ResultsFile.wave)
        )
        return list((await self.session.scalars(stmt)).all())
