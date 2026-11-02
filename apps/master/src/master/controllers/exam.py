"""Waves, check-in, sessions, the timer and autosave, and sealing results.

The master is the authority for time: every decision uses `runtime.clock.now()` and each
student's own deadline. The portal only displays what this module returns.
"""

import asyncio
import functools
import hashlib
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from exam_core.answers import InvalidAnswer, validate_answer
from exam_core.draw import Paper, draw_paper, new_seed
from exam_core.package import (
    PackageMeta,
    PackageRejected,
    WrongWaveCode,
    open_pool,
    verify_package,
)
from exam_core.questions import StudentAnswer
from exam_core.results import (
    ResultsCounts,
    ResultsPayload,
    SessionStatus,
    StudentResult,
    read_results_header,
    seal_results,
)
from exam_core.student_auth import PasswordKind, hash_exam_password, verify_exam_password
from exam_core.text import TextError, clean_text
from exam_core.timer import SessionTiming, TimingState, compute_deadline
from pydantic import TypeAdapter, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from master.enums import (
    ACTIVE_SESSION_STATES,
    RUNNING_WAVE_STATES,
    EventKind,
    PackageState,
    SessionState,
    WaveState,
)
from master.models import tables as t
from master.models.repositories import (
    AnswerRepo,
    EventRepo,
    ImageRepo,
    OutboxRepo,
    PackageRepo,
    RosterRepo,
    SessionRepo,
    SignInFailureRepo,
    WaveRepo,
)
from master.runtime import Runtime
from master.signals import Signal, SignalError

ANSWER_ADAPTER: TypeAdapter[Any] = TypeAdapter(StudentAnswer)
STUDENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
NAME_MAX_CHARS = 200
EVENTS_IN_RESULTS = 500
MAX_RESULTS_BYTES = 200 * 1024 * 1024


@dataclass(frozen=True)
class SaveOutcome:
    signal: Signal
    seq: int
    remaining_ms: int


def paper_images(paper: Paper) -> set[str]:
    """Every picture a paper shows: question images and option images."""
    found = {q.image for q in paper.questions if q.image}
    found |= {o.image for q in paper.questions for o in getattr(q, "options", ()) if o.image}
    return found


@functools.cache
def _dummy_hash() -> str:
    return hash_exam_password(secrets.token_urlsafe(16), PasswordKind.PROVIDED)


def _other_wave(
    row: t.ExamSession | None, package_id: str, wave: int, exam_ids: dict[str, str]
) -> dict[str, Any] | None:
    """Who uses this PC in another wave right now (rolling waves share the lab's PCs)."""
    if row is None or (row.package_id, row.wave) == (package_id, wave):
        return None
    return {"exam_id": exam_ids.get(row.package_id, ""), "wave": row.wave, "state": row.state.value}


def _ms(delta: timedelta) -> int:
    return int(delta.total_seconds() * 1000)


class ExamService:
    def __init__(self, runtime: Runtime) -> None:
        self.rt = runtime
        self.grace = timedelta(seconds=runtime.settings.GRACE_SECONDS)

    # ---- helpers ---------------------------------------------------------------------------

    def _now(self) -> datetime:
        return self.rt.clock.now()

    def _timing(self, session: t.ExamSession) -> SessionTiming:
        if session.started_at is None or session.deadline is None:
            raise SignalError(Signal.NOT_STARTED)
        return SessionTiming(session.started_at, session.deadline, self.grace)

    @staticmethod
    def _meta(package: t.Package) -> PackageMeta:
        return PackageMeta.model_validate(package.meta)

    async def _ready_package(self, session: AsyncSession, package_id: str) -> t.Package:
        package = await PackageRepo(session).get(package_id)
        if package is None or package.state is not PackageState.READY:
            raise SignalError(Signal.NOT_FOUND)
        return package

    async def _wave(self, session: AsyncSession, package_id: str, number: int) -> t.Wave:
        wave = await WaveRepo(session).get(package_id, number)
        if wave is None:
            raise SignalError(Signal.NOT_FOUND)
        return wave

    async def _event(
        self,
        session: AsyncSession,
        kind: EventKind,
        package_id: str | None = None,
        wave: int | None = None,
        **detail: Any,
    ) -> None:
        await EventRepo(session).record(self._now(), kind, package_id, wave, **detail)

    # ---- waves (proctor) -------------------------------------------------------------------

    async def open_wave(self, package_id: str, number: int, code: str) -> None:
        """Open a wave with its code; after a restart, the same call re-opens the pool."""
        async with self.rt.db.reader() as session:
            package = await self._ready_package(session, package_id)
            wave = await self._wave(session, package_id, number)
            running = [
                w
                for w in await WaveRepo(session).running()
                if (w.package_id, w.number) != (package_id, number)
            ]
        if wave.state not in (WaveState.SCHEDULED, *RUNNING_WAVE_STATES):
            raise SignalError(Signal.WAVE_STATE)
        if wave.state is WaveState.SCHEDULED and any(w.state is WaveState.OPEN for w in running):
            # rolling waves: the next wave may open once the running one is closed (no new
            # starts); its last students keep writing and their PCs free up as they finish
            raise SignalError(Signal.ANOTHER_WAVE_RUNNING)
        if (package_id, number) in self.rt.pools:
            return  # already open in this process

        now = self._now()
        settings = self.rt.settings
        try:
            header = await asyncio.to_thread(
                verify_package,
                package.data,
                distributor_key=self.rt.distributor_key,
                lab_id=self.rt.lab.lab_id,
                now=now,
                max_bytes=settings.PACKAGE_MAX_BYTES,
                min_kdf=settings.min_kdf,
            )
        except PackageRejected as exc:
            raise SignalError(Signal.OUTSIDE_WINDOW, exc.reason.value) from exc
        if not header.is_open_at(now):
            raise SignalError(Signal.OUTSIDE_WINDOW)
        try:
            pool = await asyncio.to_thread(open_pool, header, self.rt.keys, number, code)
        except WrongWaveCode as exc:
            async with self.rt.db.writer() as session, session.begin():
                await self._event(session, EventKind.WAVE_CODE_WRONG, package_id, number)
            raise SignalError(Signal.WAVE_CODE_WRONG) from exc

        meta = self._meta(package)
        async with self.rt.db.writer() as session, session.begin():
            wave = await self._wave(session, package_id, number)
            if wave.state is WaveState.SCHEDULED:
                wave.state = WaveState.OPEN
                wave.opened_at = now
                if wave.cutoff is None:
                    wave.cutoff = now + timedelta(
                        seconds=meta.duration_seconds, minutes=settings.LATE_START_MINUTES
                    )
                await self._event(
                    session,
                    EventKind.WAVE_OPENED,
                    package_id,
                    number,
                    cutoff=wave.cutoff.isoformat(),
                )
            else:
                await self._event(session, EventKind.WAVE_REOPENED, package_id, number)
        self.rt.pools[(package_id, number)] = pool

    async def close_wave(self, package_id: str, number: int) -> None:
        """No more check-ins or starts; students already writing finish their own time."""
        async with self.rt.db.writer() as session, session.begin():
            wave = await self._wave(session, package_id, number)
            if wave.state is WaveState.CLOSING:
                return
            if wave.state is not WaveState.OPEN:
                raise SignalError(Signal.WAVE_STATE)
            wave.state = WaveState.CLOSING
            wave.closing_at = self._now()
            await self._event(session, EventKind.WAVE_CLOSING, package_id, number)

    async def seal_wave(self, package_id: str, number: int) -> str:
        """Lock the wave's results into one sealed file in the outbox. Returns the results ID."""
        await self.sweep_timeouts()
        now = self._now()
        async with self.rt.db.writer() as session, session.begin():
            package = await self._ready_package(session, package_id)
            wave = await self._wave(session, package_id, number)
            if wave.state is not WaveState.CLOSING:
                raise SignalError(Signal.WAVE_STATE, "close the wave first")
            sessions = {
                s.student_id: s for s in await SessionRepo(session).for_wave(package_id, number)
            }
            if any(s.state is SessionState.STARTED for s in sessions.values()):
                raise SignalError(Signal.STUDENTS_STILL_WRITING)

            students = []
            for entry in await RosterRepo(session).for_wave(package_id, number):
                students.append(
                    await self._student_result(session, entry, sessions.get(entry.student_id))
                )
            events = [
                f"{e.at.isoformat(timespec='seconds')} {e.kind} {e.detail or ''}".strip()
                for e in await EventRepo(session).for_wave(package_id, number)
            ][-EVENTS_IN_RESULTS:]
            statuses = [s.status for s in students]
            payload = ResultsPayload(
                lab_id=self.rt.lab.lab_id,
                exam_id=package.exam_id,
                package_id=package_id,
                wave=number,
                created_at=now,
                students=tuple(students),
                counts=ResultsCounts(
                    roster=len(students),
                    checked_in=sum(s is not SessionStatus.ABSENT for s in statuses),
                    submitted=statuses.count(SessionStatus.SUBMITTED),
                    locked_by_timeout=statuses.count(SessionStatus.LOCKED_BY_TIMEOUT),
                ),
                events=tuple(events),
            )
            data = seal_results(
                payload, lab_keys=self.rt.keys, distributor_keys=self.rt.distributor_key
            )
            header = read_results_header(data, MAX_RESULTS_BYTES)
            await OutboxRepo(session).add(
                t.OutboxItem(
                    results_id=header.results_id,
                    package_id=package_id,
                    wave=number,
                    data=data,
                    sha256=hashlib.sha256(data).hexdigest(),
                    created_at=now,
                    attempts=0,
                    next_attempt_at=now,
                )
            )
            wave.state = WaveState.SEALED
            wave.sealed_at = now
            await self._event(
                session,
                EventKind.WAVE_SEALED,
                package_id,
                number,
                results_id=header.results_id,
                **payload.counts.model_dump(),
            )
        self.rt.pools.pop((package_id, number), None)
        return header.results_id

    async def _student_result(
        self, session: AsyncSession, entry: t.RosterEntry, row: t.ExamSession | None
    ) -> StudentResult:
        if row is None:
            return StudentResult(
                student_id=entry.student_id,
                wave=entry.wave,
                status=SessionStatus.ABSENT,
                added_at_desk=entry.added_at_desk,
            )
        common: dict[str, Any] = {
            "student_id": entry.student_id,
            "wave": entry.wave,
            "seat": row.seat,
            "added_at_desk": entry.added_at_desk,
            "seat_moves": tuple(row.seat_moves or ()),
        }
        if row.state is SessionState.CHECKED_IN:
            return StudentResult(status=SessionStatus.CHECKED_IN, **common)
        paper = Paper.model_validate(row.paper)
        answers = {
            a.question_id: ANSWER_ADAPTER.validate_python(a.answer)
            for a in await AnswerRepo(session).for_session(row.id)
        }
        status = (
            SessionStatus.SUBMITTED
            if row.state is SessionState.SUBMITTED
            else SessionStatus.LOCKED_BY_TIMEOUT
        )
        return StudentResult(
            status=status,
            seed=row.seed,
            started_at=row.started_at,
            ended_at=row.ended_at,
            seen=paper.seen,
            answers=answers,
            **common,
        )

    # ---- people (proctor) ------------------------------------------------------------------

    async def check_in(
        self,
        package_id: str,
        student_id: str,
        seat: int | None = None,
        *,
        by_student: bool = False,
    ) -> t.ExamSession:
        student_id = student_id.strip()
        try:
            async with self.rt.db.writer() as session, session.begin():
                await self._ready_package(session, package_id)
                entry = await RosterRepo(session).get(package_id, student_id)
                if entry is None:
                    raise SignalError(Signal.NOT_ON_ROSTER)
                wave = await self._wave(session, package_id, entry.wave)
                if wave.state not in (WaveState.SCHEDULED, WaveState.OPEN):
                    raise SignalError(Signal.WAVE_STATE, f"wave {entry.wave} is {wave.state.value}")
                sessions = SessionRepo(session)
                existing = await sessions.by_student(package_id, student_id)
                if existing is not None:
                    if existing.state in ACTIVE_SESSION_STATES:
                        return existing  # a second scan of the same card changes nothing
                    raise SignalError(Signal.ALREADY_FINISHED)
                taken = set(await sessions.busy_seats())  # every wave: PCs are shared
                seat = self._choose_seat(seat, taken)
                row = await sessions.add(
                    t.ExamSession(
                        package_id=package_id,
                        wave=entry.wave,
                        student_id=student_id,
                        seat=seat,
                        state=SessionState.CHECKED_IN,
                        checked_in_at=self._now(),
                        seat_moves=[],
                        last_seq=0,
                    )
                )
                await self._event(
                    session,
                    EventKind.CHECKED_IN,
                    package_id,
                    entry.wave,
                    student_id=student_id,
                    seat=seat,
                    by="student" if by_student else "proctor",
                )
                return row
        except IntegrityError as exc:
            raise SignalError(Signal.SEAT_TAKEN) from exc

    # ---- sign-in (student, at a PC) ----------------------------------------------------------

    async def sign_in(self, seat: int, student_id: str, password: str) -> dict[str, Any]:
        """A student signs in at an approved PC with their ID and exam password; that PC
        becomes their seat. Unknown ID and wrong password get the same answer, and only after
        the right password does the student learn anything else (wave not open, ...)."""
        student_id = student_id.strip()
        known_id = student_id if STUDENT_ID_RE.fullmatch(student_id) else None
        await self._check_not_locked(seat, known_id)
        entries: list[t.RosterEntry] = []
        if known_id is not None:
            async with self.rt.db.reader() as session:
                entries = await RosterRepo(session).sign_in_candidates(known_id)
        matching = [e for e in entries if await self._password_matches(e.password_hash, password)]
        if not entries:
            await self._password_matches(_dummy_hash(), password)  # same time as a real check
        if not matching:
            await self._sign_in_failed(seat, known_id)
            raise SignalError(Signal.WRONG_CREDENTIALS)

        async with self.rt.db.reader() as session:
            sessions = SessionRepo(session)
            open_entries = []
            for entry in matching:
                existing = await sessions.by_student(entry.package_id, entry.student_id)
                if existing is not None and existing.state in ACTIVE_SESSION_STATES:
                    if existing.seat != seat:
                        raise SignalError(Signal.ALREADY_SIGNED_IN)
                    return await self.portal_status(seat)  # a second press: same answer
                wave = await WaveRepo(session).get(entry.package_id, entry.wave)
                if wave is not None and wave.state is WaveState.OPEN and existing is None:
                    open_entries.append(entry)
            if not open_entries:
                finished = [
                    e for e in matching if await sessions.by_student(e.package_id, e.student_id)
                ]
                raise SignalError(Signal.ALREADY_FINISHED if finished else Signal.WAVE_NOT_OPEN)
            if await sessions.active_at_seat(seat) is not None:
                raise SignalError(Signal.SEAT_TAKEN)
        await self.check_in(open_entries[0].package_id, known_id, seat, by_student=True)
        return await self.portal_status(seat)

    async def _password_matches(self, stored: str | None, typed: str) -> bool:
        if stored is None:
            return False
        async with self.rt.password_checks:
            return await asyncio.to_thread(verify_exam_password, stored, typed)

    def _lock_window_start(self) -> datetime:
        return self._now() - timedelta(minutes=self.rt.settings.SIGN_IN_LOCK_MINUTES)

    async def _check_not_locked(self, seat: int, student_id: str | None) -> None:
        settings = self.rt.settings
        async with self.rt.db.reader() as session:
            by_student, at_pc = await SignInFailureRepo(session).since(
                self._lock_window_start(), seat=seat, student_id=student_id
            )
        if (
            by_student >= settings.SIGN_IN_MAX_FAILURES
            or at_pc >= settings.SIGN_IN_MAX_FAILURES_PER_PC
        ):
            raise SignalError(Signal.TOO_MANY_ATTEMPTS)

    async def _sign_in_failed(self, seat: int, student_id: str | None) -> None:
        async with self.rt.db.writer() as session, session.begin():
            failures = SignInFailureRepo(session)
            await failures.purge_before(self._lock_window_start())  # only recent ones matter
            await failures.add(self._now(), seat, student_id)
            await self._event(session, EventKind.SIGN_IN_FAILED, seat=seat, student_id=student_id)

    def _choose_seat(self, wanted: int | None, taken: set[int]) -> int:
        seats = sorted(self.rt.lab.seats)
        if wanted is not None:
            if wanted not in self.rt.lab.seats:
                raise SignalError(Signal.UNKNOWN_SEAT)
            if wanted in taken:
                raise SignalError(Signal.SEAT_TAKEN)
            return wanted
        free = [s for s in seats if s not in taken]
        if not free:
            raise SignalError(Signal.NO_FREE_SEAT)
        return free[0]

    async def move_seat(self, package_id: str, student_id: str, new_seat: int) -> None:
        """A PC failed: continue on another seat with the remaining time (logged)."""
        try:
            async with self.rt.db.writer() as session, session.begin():
                row = await SessionRepo(session).by_student(package_id, student_id)
                if row is None or row.state not in ACTIVE_SESSION_STATES:
                    raise SignalError(Signal.NOT_CHECKED_IN)
                # either way the student's old browser loses its token; the PC at the (new) seat
                # binds on its next request
                row.token_version += 1
                row.token_bound = False
                if new_seat == row.seat:  # "reconnect": the same PC lost the student's session
                    await self._event(
                        session,
                        EventKind.PC_RECONNECTED,
                        package_id,
                        row.wave,
                        student_id=student_id,
                        seat=row.seat,
                    )
                    return
                taken = set(await SessionRepo(session).busy_seats())
                self._choose_seat(new_seat, taken)
                row.seat_moves = [*(row.seat_moves or []), row.seat]
                old, row.seat = row.seat, new_seat
                await self._event(
                    session,
                    EventKind.SEAT_MOVED,
                    package_id,
                    row.wave,
                    student_id=student_id,
                    from_seat=old,
                    to_seat=new_seat,
                )
        except IntegrityError as exc:
            raise SignalError(Signal.SEAT_TAKEN) from exc

    async def add_to_roster(self, package_id: str, student_id: str, name: str, wave: int) -> None:
        """A student missing from the roster, added at the desk. Logged and reported."""
        student_id = student_id.strip()
        if not STUDENT_ID_RE.fullmatch(student_id):
            raise SignalError(Signal.NOT_ON_ROSTER, "student IDs are letters, digits, - or _")
        try:
            name = clean_text(name, NAME_MAX_CHARS)
        except TextError as exc:
            raise SignalError(Signal.NOT_ON_ROSTER, str(exc)) from exc
        if not name:
            raise SignalError(Signal.NOT_ON_ROSTER, "a name is required")
        async with self.rt.db.writer() as session, session.begin():
            await self._ready_package(session, package_id)
            target = await self._wave(session, package_id, wave)
            if target.state not in (WaveState.SCHEDULED, WaveState.OPEN):
                raise SignalError(Signal.WAVE_STATE)
            if await RosterRepo(session).get(package_id, student_id) is not None:
                raise SignalError(Signal.ALREADY_ON_ROSTER)
            session.add(
                t.RosterEntry(
                    package_id=package_id,
                    student_id=student_id,
                    name=name,
                    wave=wave,
                    added_at_desk=True,
                )
            )
            await self._event(
                session, EventKind.ROSTER_ADDED, package_id, wave, student_id=student_id
            )

    # ---- the portal ------------------------------------------------------------------------

    async def portal_status(self, seat: int) -> dict[str, Any]:
        now = self._now()
        async with self.rt.db.reader() as session:
            row = await SessionRepo(session).latest_at_seat(seat)
            if row is not None and self._released(row, now):
                row = None  # the student finished a while ago: the PC is free for the next one
            wave = entry = package = None
            if row is not None:
                wave = await WaveRepo(session).get(row.package_id, row.wave)
                entry = await RosterRepo(session).get(row.package_id, row.student_id)
                package = await PackageRepo(session).get(row.package_id)
        name = entry.name if entry is not None else None
        status: dict[str, Any] = {
            "seat": seat,
            "pc_address": str(self.rt.lab.seats[seat]),
            "lab_id": self.rt.lab.lab_id,
            "server_now": now.isoformat(),
        }
        if row is None or wave is None or package is None:
            return {**status, "state": "idle"}
        meta = self._meta(package)
        state = row.state.value
        remaining = None
        if row.state is SessionState.STARTED:
            timing = self._timing(row)
            if timing.state(now) is TimingState.LOCKED:
                state = SessionState.LOCKED_BY_TIMEOUT.value  # the sweep will persist it
            remaining = _ms(timing.remaining(now))
        return {
            **status,
            "state": state,
            "student_id": row.student_id,
            "student_name": name,
            "exam_title": meta.exam_title,
            "subject": meta.subject,
            "duration_seconds": meta.duration_seconds,
            "question_count": sum(rule.count for rule in meta.recipe.rules),
            "wave": row.wave,
            "wave_open": wave.state is WaveState.OPEN,
            "remaining_ms": remaining,
            "deadline": row.deadline.isoformat() if row.deadline else None,
        }

    async def start(self, seat: int) -> dict[str, Any]:
        async with self.rt.db.writer() as session, session.begin():
            row = await SessionRepo(session).latest_at_seat(seat)
            if row is None:
                raise SignalError(Signal.NOT_CHECKED_IN)
            if row.state in (SessionState.SUBMITTED, SessionState.LOCKED_BY_TIMEOUT):
                raise SignalError(Signal.ALREADY_FINISHED)
            if row.state is SessionState.CHECKED_IN:
                wave = await self._wave(session, row.package_id, row.wave)
                if wave.state is not WaveState.OPEN:
                    raise SignalError(Signal.WAVE_NOT_OPEN)
                pool = self.rt.pools.get((row.package_id, row.wave))
                if pool is None:
                    raise SignalError(Signal.WAVE_NEEDS_CODE)
                package = await self._ready_package(session, row.package_id)
                meta = self._meta(package)
                now = self._now()
                deadline = compute_deadline(
                    now, timedelta(seconds=meta.duration_seconds), wave.cutoff
                )
                if deadline <= now:
                    raise SignalError(Signal.WAVE_NOT_OPEN, "the wave's cutoff has passed")
                paper = draw_paper(pool.entries, meta.recipe, new_seed())
                await ImageRepo(session).store_many(
                    {
                        digest: pool.images[digest]
                        for digest in paper_images(paper)
                        if digest in pool.images
                    }
                )
                row.state = SessionState.STARTED
                row.seed = paper.seed
                row.paper = paper.model_dump(mode="json")
                row.started_at = now
                row.deadline = deadline
                await self._event(
                    session,
                    EventKind.SESSION_STARTED,
                    row.package_id,
                    row.wave,
                    student_id=row.student_id,
                    seat=seat,
                )
        return await self.portal_status(seat)

    async def paper(self, seat: int) -> dict[str, Any]:
        now = self._now()
        async with self.rt.db.reader() as session:
            row = await SessionRepo(session).latest_at_seat(seat)
            if row is None:
                raise SignalError(Signal.NOT_CHECKED_IN)
            if row.state is SessionState.CHECKED_IN:
                raise SignalError(Signal.NOT_STARTED)
            if row.state is not SessionState.STARTED:
                raise SignalError(Signal.ALREADY_FINISHED)
            answers = await AnswerRepo(session).for_session(row.id)
        paper = Paper.model_validate(row.paper)
        timing = self._timing(row)
        return {
            "questions": [q.model_dump(mode="json") for q in paper.questions],
            "answers": {a.question_id: {"answer": a.answer, "seq": a.seq} for a in answers},
            "last_seq": row.last_seq,
            "remaining_ms": _ms(timing.remaining(now)),
            "deadline": row.deadline.isoformat() if row.deadline else None,
            "server_now": now.isoformat(),
        }

    async def image(self, seat: int, digest: str) -> tuple[str, bytes]:
        """A picture from this seat's own paper, while the student is writing. Nothing else."""
        async with self.rt.db.reader() as session:
            row = await SessionRepo(session).latest_at_seat(seat)
            if row is None or row.state is not SessionState.STARTED:
                raise SignalError(Signal.NOT_FOUND)
            if digest not in paper_images(Paper.model_validate(row.paper)):
                raise SignalError(Signal.NOT_FOUND)
            image = await ImageRepo(session).get(digest)
        if image is None:
            raise SignalError(Signal.NOT_FOUND)
        return image.media_type, image.data

    async def save_answer(
        self, seat: int, question_id: str, seq: int, raw_answer: Any
    ) -> SaveOutcome:
        try:
            answer = ANSWER_ADAPTER.validate_python(raw_answer)
        except ValidationError as exc:
            raise SignalError(Signal.INVALID_ANSWER) from exc
        locked_now = False
        async with self.rt.db.writer() as session, session.begin():
            row = await SessionRepo(session).latest_at_seat(seat)
            if row is None:
                raise SignalError(Signal.NOT_CHECKED_IN)
            if row.state is SessionState.CHECKED_IN:
                raise SignalError(Signal.NOT_STARTED)
            if row.state is not SessionState.STARTED:
                raise SignalError(
                    Signal.TIME_UP
                    if row.state is SessionState.LOCKED_BY_TIMEOUT
                    else Signal.ALREADY_FINISHED
                )
            now = self._now()
            timing = self._timing(row)
            if not timing.accepts_writes(now):
                self._lock(row)
                await self._event(
                    session,
                    EventKind.SESSION_LOCKED,
                    row.package_id,
                    row.wave,
                    student_id=row.student_id,
                )
                locked_now = True  # commit the lock, then report it
            else:
                question = next(
                    (q for q in Paper.model_validate(row.paper).questions if q.id == question_id),
                    None,
                )
                if question is None:
                    raise SignalError(Signal.UNKNOWN_QUESTION)
                try:
                    validate_answer(question, answer)
                except InvalidAnswer as exc:
                    raise SignalError(Signal.INVALID_ANSWER, str(exc)) from exc
                saved = await AnswerRepo(session).save_if_newer(
                    row.id, question_id, answer.model_dump(mode="json"), seq, now
                )
                row.last_seq = max(row.last_seq, seq)
                outcome = SaveOutcome(
                    Signal.SAVED if saved else Signal.STALE, seq, _ms(timing.remaining(now))
                )
        if locked_now:
            raise SignalError(Signal.TIME_UP)
        return outcome

    async def submit(self, seat: int) -> dict[str, Any]:
        async with self.rt.db.writer() as session, session.begin():
            row = await SessionRepo(session).latest_at_seat(seat)
            if row is None:
                raise SignalError(Signal.NOT_CHECKED_IN)
            if row.state is SessionState.CHECKED_IN:
                raise SignalError(Signal.NOT_STARTED)
            if row.state is SessionState.STARTED:
                now = self._now()
                if self._timing(row).accepts_writes(now):
                    row.state = SessionState.SUBMITTED
                    row.ended_at = now
                    kind = EventKind.SESSION_SUBMITTED
                else:
                    self._lock(row)
                    kind = EventKind.SESSION_LOCKED
                await self._event(
                    session, kind, row.package_id, row.wave, student_id=row.student_id
                )
        return await self.portal_status(seat)

    def _released(self, row: t.ExamSession, now: datetime) -> bool:
        """A finished student's PC shows "submitted" / "time is up" for SEAT_RELEASE_SECONDS,
        then returns to the sign-in screen (even while the wave is still closing)."""
        if row.state not in (SessionState.SUBMITTED, SessionState.LOCKED_BY_TIMEOUT):
            return False
        if row.ended_at is None:
            return False
        return now - row.ended_at >= timedelta(seconds=self.rt.settings.SEAT_RELEASE_SECONDS)

    @staticmethod
    def _lock(row: t.ExamSession) -> None:
        row.state = SessionState.LOCKED_BY_TIMEOUT
        row.ended_at = row.deadline

    async def wave_running(self) -> bool:
        """A wave is open or closing (sync pauses; automatic backups run)."""
        async with self.rt.db.reader() as session:
            return bool(await WaveRepo(session).running())

    async def sweep_timeouts(self) -> int:
        """Lock every session past its deadline + grace, even if its PC is frozen or off."""
        now = self._now()
        async with self.rt.db.writer() as session, session.begin():
            rows = await SessionRepo(session).started_past(now - self.grace)
            for row in rows:
                self._lock(row)
                await self._event(
                    session,
                    EventKind.SESSION_LOCKED,
                    row.package_id,
                    row.wave,
                    student_id=row.student_id,
                )
        return len(rows)

    # ---- the proctor's view ----------------------------------------------------------------

    async def overview(self) -> list[dict[str, Any]]:
        now = self._now()
        async with self.rt.db.reader() as session:
            busy = await SessionRepo(session).busy_seats()
            exam_ids = {p.package_id: p.exam_id for p in await PackageRepo(session).ready()}
            out = []
            for package in await PackageRepo(session).ready():
                meta = self._meta(package)
                waves = []
                for wave in await WaveRepo(session).for_package(package.package_id):
                    rows = await SessionRepo(session).for_wave(package.package_id, wave.number)
                    roster = await RosterRepo(session).for_wave(package.package_id, wave.number)
                    answered = await AnswerRepo(session).counts([r.id for r in rows])
                    names = {r.student_id: r.name for r in roster}
                    people = [
                        {
                            "id": r.id,
                            "student_id": r.student_id,
                            "name": names.get(r.student_id, ""),
                            "seat": r.seat,
                            "state": r.state.value,
                            "answered": answered.get(r.id, 0),
                            "total": len((r.paper or {}).get("questions", [])),
                            "remaining_s": int(self._timing(r).remaining(now).total_seconds())
                            if r.state is SessionState.STARTED
                            else None,
                        }
                        for r in rows
                    ]
                    by_seat: dict[int, dict[str, Any]] = {}
                    for person in sorted(people, key=lambda p: p["id"]):  # newest wins a seat
                        by_seat[person["seat"]] = person
                    seats = [
                        {
                            "seat": n,
                            "address": str(addr),
                            "person": by_seat.get(n),
                            "other_wave": _other_wave(
                                busy.get(n), package.package_id, wave.number, exam_ids
                            ),
                        }
                        for n, addr in sorted(self.rt.lab.seats.items())
                    ]
                    waves.append(
                        {
                            "wave": wave,
                            "people": people,
                            "seats": seats,
                            "roster": roster,
                            "absent": [
                                r
                                for r in roster
                                if r.student_id not in {p["student_id"] for p in people}
                            ],
                            "pool_open": (package.package_id, wave.number) in self.rt.pools,
                        }
                    )
                out.append({"package": package, "meta": meta, "waves": waves})
        return out
