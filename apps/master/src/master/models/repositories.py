"""Repositories: the only code that issues queries. Callers own the transaction."""

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from master.actor import current_proctor
from master.enums import (
    ACTIVE_SESSION_STATES,
    RUNNING_WAVE_STATES,
    EventKind,
    PackageState,
    PcStatus,
    SessionState,
    WaveState,
)
from master.models import tables as t

CLOCK_FLOOR_KEY = "clock_floor"


class _Repo:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session


class MetaRepo(_Repo):
    async def get(self, key: str) -> str | None:
        row = await self.session.get(t.MetaValue, key)
        return row.value if row else None

    async def put(self, key: str, value: str) -> None:
        stmt = sqlite_insert(t.MetaValue).values(key=key, value=value)
        await self.session.execute(
            stmt.on_conflict_do_update(index_elements=["key"], set_={"value": value})
        )


class EventRepo(_Repo):
    async def record(
        self,
        at: datetime,
        kind: EventKind,
        package_id: str | None = None,
        wave: int | None = None,
        **detail: Any,
    ) -> None:
        actor = current_proctor.get()
        if actor is not None:
            detail.setdefault("proctor", actor)
        self.session.add(
            t.Event(at=at, kind=kind.value, package_id=package_id, wave=wave, detail=detail)
        )

    async def for_wave(self, package_id: str, wave: int) -> list[t.Event]:
        stmt = (
            select(t.Event)
            .where(t.Event.package_id == package_id, t.Event.wave == wave)
            .order_by(t.Event.id)
        )
        return list((await self.session.scalars(stmt)).all())

    async def latest(self, limit: int = 30) -> list[t.Event]:
        stmt = select(t.Event).order_by(t.Event.id.desc()).limit(limit)
        return list((await self.session.scalars(stmt)).all())


class PackageRepo(_Repo):
    async def get(self, package_id: str) -> t.Package | None:
        return await self.session.get(t.Package, package_id)

    async def ready_for_exam(self, exam_id: str) -> t.Package | None:
        stmt = select(t.Package).where(
            t.Package.exam_id == exam_id, t.Package.state == PackageState.READY
        )
        return await self.session.scalar(stmt)

    async def ready(self) -> list[t.Package]:
        stmt = (
            select(t.Package)
            .where(t.Package.state == PackageState.READY)
            .order_by(t.Package.valid_from)
        )
        return list((await self.session.scalars(stmt)).all())

    async def known_ids(self) -> set[str]:
        return set((await self.session.scalars(select(t.Package.package_id))).all())

    async def add(self, package: t.Package) -> None:
        self.session.add(package)
        await self.session.flush()

    async def supersede(self, package_id: str) -> None:
        await self.session.execute(
            update(t.Package)
            .where(t.Package.package_id == package_id)
            .values(state=PackageState.SUPERSEDED)
        )
        await self.session.flush()

    async def reject(self, at: datetime, sha256: str, reason: str) -> None:
        self.session.add(t.RejectedPackage(at=at, sha256=sha256, reason=reason))

    async def rejections(self, limit: int = 10) -> list[t.RejectedPackage]:
        stmt = select(t.RejectedPackage).order_by(t.RejectedPackage.id.desc()).limit(limit)
        return list((await self.session.scalars(stmt)).all())


class WaveRepo(_Repo):
    async def get(self, package_id: str, number: int) -> t.Wave | None:
        return await self.session.get(t.Wave, (package_id, number))

    async def for_package(self, package_id: str) -> list[t.Wave]:
        stmt = select(t.Wave).where(t.Wave.package_id == package_id).order_by(t.Wave.number)
        return list((await self.session.scalars(stmt)).all())

    async def running(self) -> list[t.Wave]:
        stmt = select(t.Wave).where(t.Wave.state.in_([s.value for s in RUNNING_WAVE_STATES]))
        return list((await self.session.scalars(stmt)).all())

    async def any_started_for_package(self, package_id: str) -> bool:
        count = await self.session.scalar(
            select(func.count()).where(
                t.Wave.package_id == package_id, t.Wave.state != WaveState.SCHEDULED
            )
        )
        return bool(count)


class RosterRepo(_Repo):
    async def get(self, package_id: str, student_id: str) -> t.RosterEntry | None:
        return await self.session.get(t.RosterEntry, (package_id, student_id))

    async def for_wave(self, package_id: str, wave: int) -> list[t.RosterEntry]:
        stmt = (
            select(t.RosterEntry)
            .where(t.RosterEntry.package_id == package_id, t.RosterEntry.wave == wave)
            .order_by(t.RosterEntry.student_id)
        )
        return list((await self.session.scalars(stmt)).all())

    async def add_many(self, rows: Sequence[t.RosterEntry]) -> None:
        self.session.add_all(rows)
        await self.session.flush()

    async def sign_in_candidates(self, student_id: str) -> list[t.RosterEntry]:
        """This student's places, with a password, in the packages ready on this master."""
        stmt = (
            select(t.RosterEntry)
            .join(t.Package, t.Package.package_id == t.RosterEntry.package_id)
            .where(
                t.RosterEntry.student_id == student_id,
                t.RosterEntry.password_hash.is_not(None),
                t.Package.state == PackageState.READY,
            )
            .order_by(t.Package.valid_from)
        )
        return list((await self.session.scalars(stmt)).all())


class SignInFailureRepo(_Repo):
    async def add(self, at: datetime, seat: int, student_id: str | None) -> None:
        self.session.add(t.SignInFailure(at=at, seat=seat, student_id=student_id))
        await self.session.flush()

    async def since(self, since: datetime, *, seat: int, student_id: str | None) -> tuple[int, int]:
        """Recent failures (for this student, at this PC)."""
        recent = t.SignInFailure.at >= since
        at_pc = await self.session.scalar(
            select(func.count())
            .select_from(t.SignInFailure)
            .where(recent, t.SignInFailure.seat == seat)
        )
        by_student = 0
        if student_id is not None:
            by_student = await self.session.scalar(
                select(func.count())
                .select_from(t.SignInFailure)
                .where(recent, t.SignInFailure.student_id == student_id)
            )
        return int(by_student or 0), int(at_pc or 0)

    async def purge_before(self, before: datetime) -> None:
        await self.session.execute(delete(t.SignInFailure).where(t.SignInFailure.at < before))


class SessionRepo(_Repo):
    async def by_student(self, package_id: str, student_id: str) -> t.ExamSession | None:
        stmt = select(t.ExamSession).where(
            t.ExamSession.package_id == package_id, t.ExamSession.student_id == student_id
        )
        return await self.session.scalar(stmt)

    async def latest_at_seat(self, seat: int) -> t.ExamSession | None:
        """The session this PC belongs to: the newest one at the seat in an unsealed wave."""
        stmt = (
            select(t.ExamSession)
            .join(
                t.Wave,
                (t.Wave.package_id == t.ExamSession.package_id)
                & (t.Wave.number == t.ExamSession.wave),
            )
            .where(
                t.ExamSession.seat == seat,
                t.Wave.state.in_(
                    [WaveState.SCHEDULED.value, WaveState.OPEN.value, WaveState.CLOSING.value]
                ),
            )
            .order_by(t.ExamSession.id.desc())
            .limit(1)
        )
        return await self.session.scalar(stmt)

    async def active_at_seat(self, seat: int) -> t.ExamSession | None:
        """A student checked in or writing at this seat (any exam), if any."""
        stmt = select(t.ExamSession).where(
            t.ExamSession.seat == seat,
            t.ExamSession.state.in_([s.value for s in ACTIVE_SESSION_STATES]),
        )
        return await self.session.scalar(stmt.limit(1))

    async def busy_seats(self) -> dict[int, t.ExamSession]:
        """Seats with a student checked in or writing, in any exam and wave (rolling waves: the
        next wave fills PCs while the previous one's last students are still writing)."""
        stmt = select(t.ExamSession).where(
            t.ExamSession.state.in_([s.value for s in ACTIVE_SESSION_STATES])
        )
        return {row.seat: row for row in (await self.session.scalars(stmt)).all()}

    async def for_wave(self, package_id: str, wave: int) -> list[t.ExamSession]:
        stmt = (
            select(t.ExamSession)
            .where(t.ExamSession.package_id == package_id, t.ExamSession.wave == wave)
            .order_by(t.ExamSession.seat)
        )
        return list((await self.session.scalars(stmt)).all())

    async def started_past(self, cutoff: datetime) -> list[t.ExamSession]:
        """STARTED sessions whose deadline is before `cutoff` (now minus grace)."""
        stmt = select(t.ExamSession).where(
            t.ExamSession.state == SessionState.STARTED,
            t.ExamSession.deadline < cutoff,
        )
        return list((await self.session.scalars(stmt)).all())

    async def add(self, row: t.ExamSession) -> t.ExamSession:
        self.session.add(row)
        await self.session.flush()
        return row


class AnswerRepo(_Repo):
    async def counts(self, session_ids: Sequence[int]) -> dict[int, int]:
        """How many questions each session has an answer for (one query for a whole wave)."""
        if not session_ids:
            return {}
        stmt = (
            select(t.Answer.session_id, func.count())
            .where(t.Answer.session_id.in_(set(session_ids)))
            .group_by(t.Answer.session_id)
        )
        return {row[0]: row[1] for row in (await self.session.execute(stmt)).all()}

    async def save_if_newer(
        self, session_id: int, question_id: str, answer: dict[str, Any], seq: int, at: datetime
    ) -> bool:
        """Upsert keyed by (session, question); only a higher sequence number replaces a row.

        Returns False when an equal or newer write is already stored (a retry or a reordering).
        """
        stmt = sqlite_insert(t.Answer).values(
            session_id=session_id, question_id=question_id, answer=answer, seq=seq, saved_at=at
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["session_id", "question_id"],
            set_={
                "answer": stmt.excluded.answer,
                "seq": stmt.excluded.seq,
                "saved_at": stmt.excluded.saved_at,
            },
            where=t.Answer.seq < stmt.excluded.seq,
        ).returning(t.Answer.seq)
        return (await self.session.execute(stmt)).first() is not None

    async def for_session(self, session_id: int) -> list[t.Answer]:
        stmt = select(t.Answer).where(t.Answer.session_id == session_id)
        return list((await self.session.scalars(stmt)).all())


class OutboxRepo(_Repo):
    async def add(self, item: t.OutboxItem) -> None:
        self.session.add(item)
        await self.session.flush()

    async def due(self, now: datetime) -> list[t.OutboxItem]:
        stmt = (
            select(t.OutboxItem)
            .where(t.OutboxItem.acknowledged_at.is_(None), t.OutboxItem.next_attempt_at <= now)
            .order_by(t.OutboxItem.created_at)
        )
        return list((await self.session.scalars(stmt)).all())

    async def get(self, results_id: str) -> t.OutboxItem | None:
        return await self.session.get(t.OutboxItem, results_id)

    async def mark_for_resend(self, since: datetime, now: datetime) -> int:
        """Results sealed since `since` that the distributor acknowledged go out again (after
        it was restored from an older backup). Its upload is idempotent: a file it still has
        just gets its receipt back."""
        result = await self.session.execute(
            update(t.OutboxItem)
            .where(t.OutboxItem.acknowledged_at.is_not(None), t.OutboxItem.created_at >= since)
            .values(acknowledged_at=None, next_attempt_at=now, attempts=0, last_error=None)
        )
        return result.rowcount or 0

    async def all(self) -> list[t.OutboxItem]:
        stmt = select(t.OutboxItem).order_by(t.OutboxItem.created_at.desc())
        return list((await self.session.scalars(stmt)).all())


class PcRepo(_Repo):
    async def all(self) -> list[t.Pc]:
        return list(
            (await self.session.scalars(select(t.Pc).order_by(t.Pc.seat, t.Pc.address))).all()
        )

    async def get(self, address: str) -> t.Pc | None:
        return await self.session.get(t.Pc, address)

    async def by_seat(self, seat: int) -> t.Pc | None:
        return await self.session.scalar(select(t.Pc).where(t.Pc.seat == seat))

    async def add_pending(self, address: str, now: datetime) -> bool:
        """Record a newly seen PC (idempotent); True if it was new."""
        result = await self.session.execute(
            sqlite_insert(t.Pc)
            .values(
                address=address,
                seat=None,
                status=PcStatus.PENDING.value,
                first_seen=now,
                changed_at=now,
            )
            .on_conflict_do_nothing()
        )
        return result.rowcount == 1


class ImageRepo(_Repo):
    async def store_many(self, images: dict[str, Any]) -> None:
        """Content-addressed: storing the same picture twice is a no-op."""
        for digest, image in images.items():
            stmt = sqlite_insert(t.Image).values(
                sha256=digest, media_type=image.media_type.value, data=image.data
            )
            await self.session.execute(stmt.on_conflict_do_nothing(index_elements=["sha256"]))

    async def get(self, digest: str) -> t.Image | None:
        return await self.session.get(t.Image, digest)
