"""Phase 6 acceptance: 48 seats x 3 waves through a real master and distributor, network sync only.

- Wave 1: the link is up; results arrive as soon as the wave is sealed.
- Wave 2: the link is down during the wave; mid-wave the master crashes and comes back with the
  system clock 10 minutes behind; the proctor re-enters the wave code; students carry on.
- After wave 2 the link stays down: its results wait in the outbox. Wave 3 runs; mid-wave the
  system clock jumps 2 hours ahead (the timer must not care). The link returns: both waves arrive.
- At the distributor: every wave received once, every count matches, and every student's mark
  equals a score computed here, independently, from the answers they saved and the answer keys.

Students are `exam_tools.simulate` (the same code as `exam-tools simulate-students`), each seat
on its own address. In each wave 2 roster students never come, 6 walk away (locked at the
deadline) and 40 submit.
"""

import asyncio
import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from distributor.controllers.exams import ExamController
from distributor.controllers.labs import LabController
from distributor.controllers.marks import MarksController
from distributor.models import tables as dt
from distributor.models.repositories import UserRepo
from distributor.sync.app import create_sync_app
from exam_core.enums import QuestionType
from exam_core.recipe import RecipeRule
from exam_tools.simulate import Behaviour, StudentRun, run_student
from master.controllers.clock import ClockKeeper, start_clock
from master.controllers.exam import ExamService
from master.controllers.sync import DistributorClient, SyncWorker
from master.db import open_database
from master.models.repositories import OutboxRepo
from master.web.portal_app import create_portal_app
from sqlalchemy import select

from tests.distributor.helpers import roster_xlsx
from tests.distributor.test_exams_packages import _bank_and_recipe
from tests.integration.test_master_distributor import Link
from tests.master.conftest import (
    DISTRIBUTOR,
    LAB,
    FakeClock,
    make_settings,
    migrate,
    runtime_for,
)

SEATS = 48
WAVES = 3
ABSENT, ABANDON = 2, 6  # per wave; the rest (40) submit
DURATION = 60  # seconds: keeps the master's clock within the sync skew window over 3 waves
GRACE = 5
LAB_ID = LAB.owner_id
RULES = (
    RecipeRule(type=QuestionType.MCQ, count=3),
    RecipeRule(type=QuestionType.TRUE_FALSE, count=1),
    RecipeRule(type=QuestionType.WORD_BANK, count=1),
)


def address(seat: int) -> str:
    return f"10.20.0.{seat}"


def student_id(wave: int, n: int) -> str:
    return f"26{wave}{n:03d}"


# ---- the lab ---------------------------------------------------------------------------------


class Lab:
    """The master as the PCs see it. A crash swaps the runtime; PCs keep their addresses."""

    def __init__(self, runtime, clock: FakeClock, settings) -> None:
        self.runtime, self.clock, self.settings = runtime, clock, settings
        self.portal = create_portal_app(runtime)
        self.writing_seat = 0

    def restart(self, runtime) -> None:
        self.runtime = runtime
        self.portal = create_portal_app(runtime)

    def pc(self, seat: int) -> httpx.AsyncClient:
        lab = self

        class SeatTransport(httpx.AsyncBaseTransport):  # always the current master
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                inner = httpx.ASGITransport(app=lab.portal, client=(address(seat), 40000))
                return await inner.handle_async_request(request)

        return httpx.AsyncClient(
            transport=SeatTransport(), base_url="https://master"
        )  # Secure cookies, as with TLS


class Checkpoint:
    """Every student pauses once, after their first answer, until `action` has run."""

    def __init__(self, parties: int, action) -> None:
        self.parties, self.action = parties, action
        self.arrived = 0
        self.done = asyncio.Event()

    def pause_for_student(self):
        paused = False

        async def pause() -> None:
            nonlocal paused
            if paused:
                return
            paused = True
            self.arrived += 1
            if self.arrived == self.parties:
                await self.action()
                self.done.set()
            await self.done.wait()

        return pause


# ---- answers with a known score (the test's own oracle, independent of exam_core) -------------


class Oracle:
    def __init__(self, keys: dict[str, dict], seed: int) -> None:
        self.keys = keys
        self.rng = random.Random(seed)

    def choose(self, question: dict) -> dict:
        key = self.keys[question["id"]]
        right = self.rng.random() < 0.6
        if question["type"] == "mcq":
            correct = list(key["correct_option_ids"])
            wrong = [o["id"] for o in question["options"] if o["id"] not in correct]
            if right or not wrong:
                return {"type": "mcq", "selected_option_ids": correct}
            picks = 1 if question["selection"] == "single" else self.rng.randint(1, len(wrong))
            return {"type": "mcq", "selected_option_ids": self.rng.sample(wrong, picks)}
        if question["type"] == "true_false":
            return {"type": "true_false", "value": key["correct"] if right else not key["correct"]}
        blanks = sorted(key["blanks"], key=int)
        filled = len(blanks) if right else self.rng.randint(0, len(blanks) - 1)
        return {"type": "word_bank", "blanks": {n: key["blanks"][n] for n in blanks[:filled]}}

    def score(self, question: dict, answer: dict | None) -> Decimal:
        if answer is None:
            return Decimal(0)
        key, points = self.keys[question["id"]], Decimal(question["points"])
        if question["type"] == "mcq":
            exact = sorted(answer["selected_option_ids"]) == sorted(key["correct_option_ids"])
            return points if exact else Decimal(0)
        if question["type"] == "true_false":
            return points if answer["value"] == key["correct"] else Decimal(0)
        right = sum(answer["blanks"].get(n) == w for n, w in key["blanks"].items())
        return points * right / len(key["blanks"])


# ---- setup --------------------------------------------------------------------------------------


async def _publish(db, settings) -> dict[int, str]:
    await _bank_and_recipe(db, settings, RULES)
    async with db.sessionmaker() as session:
        labs = LabController(session)
        await labs.save_lab(LAB_ID, "Simulation lab", SEATS, "t")
        public = LAB.public()
        await labs.enroll(public, public.signing_fingerprint, public.encryption_fingerprint, "t")
    now = datetime.now(UTC)
    async with db.sessionmaker() as session:
        await ExamController(session, settings).create(
            exam_id="sim-mid",
            subject_code="CS101",
            recipe_name="Midterm",
            title="Simulation midterm",
            duration_seconds=DURATION,
            valid_from=now - timedelta(hours=1),
            valid_until=now + timedelta(days=1),
            lab_ids=[LAB_ID],
        )
    roster = [
        (student_id(w, n), f"Student {w}-{n}", w)
        for w in range(1, WAVES + 1)
        for n in range(1, SEATS + 1)
    ]
    async with db.sessionmaker() as session:
        await ExamController(session, settings).import_roster(
            "sim-mid", LAB_ID, roster_xlsx(roster), "t"
        )
    async with db.sessionmaker() as session:
        await ExamController(session, settings).build_packages("sim-mid", DISTRIBUTOR, "t")
    async with db.sessionmaker() as session:
        await ExamController(session, settings).publish("sim-mid", "t")
    async with db.sessionmaker() as session:
        codes = await ExamController(session, settings).wave_codes("sim-mid", "t")
    return {wave: code for _, wave, code in codes}


async def _keys(db) -> dict[str, dict]:
    async with db.sessionmaker() as session:
        rows = (await session.scalars(select(dt.Question))).all()
    return {q.id: q.key for q in rows}


@pytest.fixture
async def world(db, settings, tmp_path: Path):
    codes = await _publish(db, settings)
    sync_app = create_sync_app(settings)
    sync_app.state.db = db
    sync_app.state.distributor_keys = DISTRIBUTOR
    link = Link(sync_app)
    master_settings = make_settings(
        tmp_path, DISTRIBUTOR_URL="http://distributor", GRACE_SECONDS=GRACE
    )
    master_settings.LAB_CONFIG_PATH.write_text(
        f"lab_id: {LAB_ID}\nseats:\n"
        + "".join(f"  {s}: {address(s)}\n" for s in range(1, SEATS + 1))
    )
    await asyncio.to_thread(migrate, master_settings)
    clock = FakeClock(datetime.now(UTC))
    lab = Lab(runtime_for(master_settings, clock), clock, master_settings)
    clients = []

    def sync_worker() -> SyncWorker:
        client = DistributorClient(lab.runtime, transport=link)
        clients.append(client)
        return SyncWorker(lab.runtime, client)

    yield {"db": db, "codes": codes, "link": link, "lab": lab, "sync": sync_worker}
    for client in clients:
        await client.close()
    await lab.runtime.db.close()


async def _crash_and_restart(lab: Lab, package_id: str, wave: int, code: str) -> None:
    """The master dies, its PC clock comes back 10 minutes behind, the proctor re-enters the code.

    Before dying, the master's ticker has saved its clock floor, as it does every few seconds."""
    await ClockKeeper(lab.runtime.db, lab.runtime.clock, timedelta(seconds=2)).tick()
    await lab.runtime.db.close()
    lab.clock.wall_value -= timedelta(minutes=10)
    db = open_database(lab.settings.sqlite_path)
    floor_clock = await start_clock(
        db, timedelta(seconds=lab.settings.TICK_SECONDS), wall=lab.clock.wall
    )
    await db.close()
    assert floor_clock.started_behind_floor  # the master noticed the clock went back
    lab.restart(runtime_for(lab.settings, lab.clock, floor=floor_clock.now()))
    await ExamService(lab.runtime).open_wave(package_id, wave, code)


async def _run_wave(world, wave: int, oracle: Oracle, *, event=None) -> list[StudentRun]:
    lab: Lab = world["lab"]
    exam = ExamService(lab.runtime)
    package_id = (await exam.overview())[0]["package"].package_id
    await exam.open_wave(package_id, wave, world["codes"][wave])
    rng = random.Random(wave)
    present = rng.sample(range(1, SEATS + 1), SEATS - ABSENT)
    walk_away = set(rng.sample(present, ABANDON))
    seats = {}
    for n in present:
        row = await exam.check_in(package_id, student_id(wave, n))
        seats[row.seat] = Behaviour.ABANDON if n in walk_away else Behaviour.SUBMIT

    lab.writing_seat = next(seat for seat, b in seats.items() if b is Behaviour.SUBMIT)
    checkpoint = Checkpoint(len(seats), lambda: event(package_id)) if event else None
    clients = {seat: lab.pc(seat) for seat in seats}
    try:
        runs = await asyncio.gather(
            *(
                run_student(
                    clients[seat],
                    seat,
                    behaviour,
                    oracle.choose,
                    pause=checkpoint.pause_for_student() if checkpoint else None,
                )
                for seat, behaviour in seats.items()
            )
        )
    finally:
        for client in clients.values():
            await client.aclose()

    lab.clock.advance(DURATION + GRACE + 1)
    exam = ExamService(lab.runtime)  # (the runtime may have been replaced by a restart)
    assert await exam.sweep_timeouts() == ABANDON  # walked away: locked by the master itself
    await exam.close_wave(package_id, wave)
    await exam.seal_wave(package_id, wave)
    return list(runs)


async def test_three_waves_of_48_over_the_network_with_a_crash_a_bad_clock_and_an_outage(
    world,
) -> None:
    lab: Lab = world["lab"]
    link = world["link"]
    pulled = await world["sync"]().run_once()
    assert len(pulled.imported) == 1 and not pulled.errors  # the package came over the link

    keys = await _keys(world["db"])
    oracle = Oracle(keys, seed=6)
    runs: dict[int, list[StudentRun]] = {}

    # wave 1: link up, results delivered at once
    runs[1] = await _run_wave(world, 1, oracle)
    assert len((await world["sync"]().run_once()).acknowledged) == 1

    # wave 2: link down during the wave; the master crashes mid-wave with the clock set back
    link.down = True

    async def crash(package_id: str) -> None:
        await _crash_and_restart(lab, package_id, 2, world["codes"][2])

    runs[2] = await _run_wave(world, 2, oracle, event=crash)
    failed = await world["sync"]().run_once()
    assert failed.errors and not failed.acknowledged  # still down: results wait in the outbox

    # wave 3: still down; mid-wave the system clock jumps 2 hours ahead
    async def clock_jump(package_id: str) -> None:
        exam = ExamService(lab.runtime)
        before = await exam.portal_status(lab.writing_seat)
        lab.clock.wall_value += timedelta(hours=2)
        after = await exam.portal_status(lab.writing_seat)
        assert after["state"] == "started"
        assert (after["remaining_ms"], after["deadline"]) == (
            before["remaining_ms"],
            before["deadline"],
        )  # the timer runs on the monotonic clock: a wall-clock jump changes nothing

    runs[3] = await _run_wave(world, 3, oracle, event=clock_jump)
    async with lab.runtime.db.reader() as session:
        waiting = [i for i in await OutboxRepo(session).all() if i.acknowledged_at is None]
    assert len(waiting) == 2  # waves 2 and 3 wait in the outbox

    # the link returns: both waiting waves arrive
    link.down = False
    lab.clock.advance(60)  # past the retry backoff
    delivered = await world["sync"]().run_once()
    assert len(delivered.acknowledged) == 2 and not delivered.errors

    for wave, wave_runs in runs.items():
        problems = [(r.seat, r.errors) for r in wave_runs if not r.ok]
        assert not problems, f"wave {wave}: {problems}"
        assert all(r.stale_ignored == 1 for r in wave_runs)  # every replayed old write ignored
        states = sorted(r.final_state for r in wave_runs)
        assert states.count("submitted") == SEATS - ABSENT - ABANDON
        # walked-away students read their state before the deadline passed
        assert states.count("started") == ABANDON

    # the distributor: every wave once, counts right, every mark equal to the oracle's score
    async with world["db"].sessionmaker() as session:
        files = (await session.scalars(select(dt.ResultsFile))).all()
        user = await UserRepo(session).by_username("dr.amal")
    assert sorted(f.wave for f in files) == [1, 2, 3]
    for f in files:
        assert f.payload["counts"] == {
            "roster": SEATS,
            "checked_in": SEATS - ABSENT,
            "submitted": SEATS - ABSENT - ABANDON,
            "locked_by_timeout": ABANDON,
        }
    async with world["db"].sessionmaker() as session:
        report = await MarksController(session).report("sim-mid", user, datetime.now(UTC))
    assert report.waves_received == WAVES and report.problems == 0
    marks = {r.student_id: r.mark for r in report.rows}

    papers = {}
    for wave_runs in runs.values():
        for r in wave_runs:
            papers[r.student_id] = r
    assert len(papers) == WAVES * (SEATS - ABSENT)
    checked = 0
    for sid, run in papers.items():
        mark = marks[sid]
        questions = {q.question_id: q for q in mark.questions}
        assert len(questions) == run.questions == 5
        public = await _public_questions(world["db"], list(questions))
        expected = sum(
            (oracle.score(public[qid], run.saved.get(qid)) for qid in questions), Decimal(0)
        )
        assert mark.score == expected.quantize(mark.score), (sid, mark.score, expected)
        checked += 1
    assert checked == 138
    absent = [r for r in report.rows if r.status == "absent"]
    assert len(absent) == WAVES * ABSENT and all(r.mark.score is None for r in absent)


async def _public_questions(db, ids: list[str]) -> dict[str, dict]:
    async with db.sessionmaker() as session:
        rows = (await session.scalars(select(dt.Question).where(dt.Question.id.in_(ids)))).all()
    return {q.id: q.public for q in rows}
