"""Phase 5 acceptance: a wave run on a real master arrives over the network and is marked
correctly (shuffled options, partial word-bank credit), a missing wave is flagged, the dispute
view shows exactly what the student saw, and the CSV is safe to open."""

import asyncio
import csv
import io
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from distributor.controllers.marks import MarksController, WaveState, csv_safe
from distributor.controllers.results import ResultsController
from distributor.enums import AuditAction
from distributor.models import tables as dt
from distributor.models.repositories import UserRepo
from distributor.signals import Signal, SignalError
from distributor.sync.app import create_sync_app
from exam_core.enums import GradeStatus, QuestionType
from exam_core.marking import CountIssueKind
from exam_core.questions import McqAnswer, TrueFalseAnswer, WordBankAnswer
from exam_core.recipe import RecipeRule
from exam_core.results import ResultsCounts, ResultsPayload, seal_results
from master.controllers.exam import ExamService
from master.controllers.sync import DistributorClient, SyncWorker
from sqlalchemy import select

from tests.distributor.helpers import add_doctor, signed_in
from tests.integration.test_master_distributor import Link, _publish
from tests.master.conftest import DISTRIBUTOR, LAB, FakeClock, make_settings, migrate, runtime_for

RULES = (
    RecipeRule(type=QuestionType.MCQ, count=1),
    RecipeRule(type=QuestionType.TRUE_FALSE, count=1),
    RecipeRule(type=QuestionType.WORD_BANK, count=1),
)
ROSTER = (
    ("2026001", "سارة أحمد", 1),
    ("2026002", "@SUM(1+1)", 1),  # text a spreadsheet would run as a formula
    ("2026003", "Wave Two", 2),
)


@pytest.fixture
async def wave(db, settings, tmp_path: Path):
    """Wave 1 run on the master and pushed; wave 2 never runs. Returns what the student did."""
    codes = await _publish(db, settings, RULES, ROSTER)
    sync_app = create_sync_app(settings)
    sync_app.state.db = db
    sync_app.state.distributor_keys = DISTRIBUTOR
    master_settings = make_settings(tmp_path, DISTRIBUTOR_URL="http://distributor")
    await asyncio.to_thread(migrate, master_settings)
    runtime = runtime_for(master_settings, FakeClock(datetime.now(UTC)))
    client = DistributorClient(runtime, transport=Link(sync_app))
    worker = SyncWorker(runtime, client)
    await worker.run_once()

    exam = ExamService(runtime)
    package_id = (await exam.overview())[0]["package"].package_id
    await exam.open_wave(package_id, 1, codes[1])
    await exam.check_in(package_id, "2026001", 1)
    await exam.start(1)
    paper = (await exam.paper(1))["questions"]
    keys = await _keys(db, paper)
    by_type = {q["type"]: q for q in paper}

    mcq, tf, wb = by_type["mcq"], by_type["true_false"], by_type["word_bank"]
    wb_key = keys[wb["id"]]["blanks"]
    assert len(wb_key) >= 2, "the sample word bank needs several blanks for partial credit"
    answers = {
        mcq["id"]: McqAnswer(selected_option_ids=tuple(keys[mcq["id"]]["correct_option_ids"])),
        tf["id"]: TrueFalseAnswer(value=not keys[tf["id"]]["correct"]),  # wrong on purpose
        wb["id"]: WordBankAnswer(blanks={1: wb_key["1"]}),  # one blank right, the rest empty
    }
    for seq, (question_id, answer) in enumerate(answers.items(), start=1):
        await exam.save_answer(1, question_id, seq, answer.model_dump(mode="json"))
    await exam.submit(1)
    await exam.close_wave(package_id, 1)
    await exam.seal_wave(package_id, 1)
    assert (await worker.run_once()).acknowledged

    await add_doctor(db, settings, "dr.other")  # owns no subject
    yield {"paper": paper, "keys": keys, "mcq": mcq, "tf": tf, "wb": wb, "db": db}
    await client.close()
    await runtime.db.close()


async def _keys(db, paper) -> dict[str, dict]:
    async with db.sessionmaker() as session:
        rows = await session.scalars(
            select(dt.Question).where(dt.Question.id.in_([q["id"] for q in paper]))
        )
        return {
            q.id: q.key
            for q in rows
            if (q.id, q.version) in {(p["id"], p["version"]) for p in paper}
        }


async def _user(db, username: str) -> dt.User:
    async with db.sessionmaker() as session:
        return await UserRepo(session).by_username(username)


async def test_a_wave_is_marked_correctly(wave) -> None:
    db = wave["db"]
    async with db.sessionmaker() as session:
        report = await MarksController(session).report(
            "cs101-mid", await _user(db, "dr.amal"), datetime.now(UTC)
        )
    rows = {r.student_id: r for r in report.rows}
    mark = rows["2026001"].mark
    by_id = {r.question_id: r for r in mark.questions}
    mcq, tf, wb = wave["mcq"], wave["tf"], wave["wb"]
    assert by_id[mcq["id"]].status is GradeStatus.CORRECT
    assert by_id[tf["id"]].status is GradeStatus.INCORRECT
    assert by_id[wb["id"]].status is GradeStatus.PARTIAL
    blanks = len(wave["keys"][wb["id"]]["blanks"])
    wb_score = Decimal(wb["points"]) / blanks
    assert by_id[wb["id"]].score == wb_score.quantize(by_id[wb["id"]].score)
    assert mark.score == by_id[mcq["id"]].score + by_id[wb["id"]].score
    assert mark.max_score == mcq["points"] + tf["points"] + wb["points"]

    assert rows["2026002"].status == "absent" and rows["2026002"].mark.score is None
    assert rows["2026003"].status == "not_received" and rows["2026003"].mark is None
    assert report.submitted == 1 and report.waves_received == 1


async def test_a_wave_that_never_reports_is_flagged_and_then_missing(wave) -> None:
    db = wave["db"]
    async with db.sessionmaker() as session:
        report = await MarksController(session).report(
            "cs101-mid", await _user(db, "dr.amal"), datetime.now(UTC)
        )
    states = {(w.wave): w for w in report.waves}
    assert states[1].state is WaveState.RECEIVED and states[1].issues == []
    assert states[2].state is WaveState.WAITING
    assert [i.kind for i in states[2].issues] == [CountIssueKind.WAVE_MISSING]

    after_window = datetime.now(UTC) + timedelta(days=2)
    async with db.sessionmaker() as session:
        later = await MarksController(session).report(
            "cs101-mid", await _user(db, "dr.amal"), after_window
        )
    assert {w.wave: w.state for w in later.waves}[2] is WaveState.MISSING
    assert later.problems == 1


async def test_the_dispute_view_shows_what_the_student_saw(wave) -> None:
    db = wave["db"]
    async with db.sessionmaker() as session:
        review = await MarksController(session).review(
            "cs101-mid", "2026001", await _user(db, "dr.amal")
        )
    shown = [q["id"] for q in wave["paper"]]
    assert [item.question.id for item in review.questions] == shown
    for item, on_screen in zip(review.questions, wave["paper"], strict=True):
        if on_screen["type"] == "mcq":
            assert [o.id for o in item.question.options] == [o["id"] for o in on_screen["options"]]
        if on_screen["type"] == "word_bank":
            assert [w.id for w in item.question.bank] == [w["id"] for w in on_screen["bank"]]
    assert review.started_at is not None and review.ended_at is not None


async def test_only_owners_and_the_coordinator_see_results(wave, settings) -> None:
    db = wave["db"]
    async with db.sessionmaker() as session:
        with pytest.raises(SignalError) as refused:
            await MarksController(session).report(
                "cs101-mid", await _user(db, "dr.other"), datetime.now(UTC)
            )
    assert refused.value.signal is Signal.NOT_FOUND
    async with db.sessionmaker() as session:
        assert await MarksController(session).exams(await _user(db, "dr.other")) == []

    owner = await signed_in(db, settings, "dr.amal")
    assert (await owner.client.get("/results")).status_code == 200
    page = await owner.client.get("/results/cs101-mid")
    assert page.status_code == 200 and "Roster check" in page.text and "سارة أحمد" in page.text
    # htmx must not inject its own <style>: the CSP blocks it (seen in a real browser)
    assert "includeIndicatorStyles" in page.text
    student = await owner.client.get("/results/cs101-mid/students/2026001")
    assert student.status_code == 200 and "Student's choice" in student.text

    other = await signed_in(db, settings, "dr.other")
    for path in (
        "/results/cs101-mid",
        "/results/cs101-mid/results.csv",
        "/results/cs101-mid/students/2026001",
    ):
        assert (await other.client.get(path)).status_code == 404, path


async def test_the_csv_is_complete_safe_and_audited(wave, settings) -> None:
    db = wave["db"]
    owner = await signed_in(db, settings, "dr.amal")
    response = await owner.client.get("/results/cs101-mid/results.csv")
    assert response.status_code == 200
    assert response.headers["content-disposition"] == 'attachment; filename="cs101-mid-results.csv"'
    assert response.content.startswith(b"\xef\xbb\xbf")  # BOM: Excel reads the Arabic names
    rows = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
    by_id = {r["student_id"]: r for r in rows}
    assert set(by_id) == {"2026001", "2026002", "2026003"}
    assert by_id["2026001"]["status"] == "submitted" and by_id["2026001"]["score"]
    assert by_id["2026002"]["name"] == "'@SUM(1+1)"  # not a live formula
    assert by_id["2026003"]["status"] == "not_received"
    async with db.sessionmaker() as session:
        logged = await session.scalar(
            select(dt.AuditEntry).where(dt.AuditEntry.action == AuditAction.RESULTS_EXPORTED)
        )
    assert logged is not None and logged.actor == "dr.amal"


def test_csv_cells_that_look_like_formulas_are_neutralised() -> None:
    for value in ("=1+1", "+1", "-1", "@SUM(A1)", "\tx"):
        assert csv_safe(value).startswith("'")
    assert csv_safe("سارة") == "سارة" and csv_safe("2026001") == "2026001"


async def _receive(db, settings, *, package_id: str, wave: int) -> None:
    payload = ResultsPayload(
        lab_id=LAB.owner_id,
        exam_id="cs101-mid",
        package_id=package_id,
        wave=wave,
        created_at=datetime.now(UTC),
        students=(),
        counts=ResultsCounts(roster=0, checked_in=0, submitted=0, locked_by_timeout=0),
    )
    data = seal_results(payload, lab_keys=LAB, distributor_keys=DISTRIBUTOR.public())
    async with db.sessionmaker() as session:
        await ResultsController(session, settings, DISTRIBUTOR).receive(LAB.owner_id, data)


async def test_results_for_a_package_or_wave_never_issued_to_the_lab_are_refused(
    wave, settings
) -> None:
    db = wave["db"]
    async with db.sessionmaker() as session:
        package_id = await session.scalar(
            select(dt.Package.id).where(dt.Package.lab_id == LAB.owner_id)
        )
    for bad_package, bad_wave in (("f" * 32, 2), (package_id, 9)):
        with pytest.raises(SignalError) as refused:
            await _receive(db, settings, package_id=bad_package, wave=bad_wave)
        assert refused.value.signal is Signal.RESULTS_REJECTED
    await _receive(db, settings, package_id=package_id, wave=2)  # the real wave 2 is accepted


def test_option_letters_follow_the_question_direction_like_the_kiosk() -> None:
    from types import SimpleNamespace

    from distributor.web.templating import option_letter

    def q(direction: str, text: str = "") -> SimpleNamespace:
        return SimpleNamespace(dir=direction, text=text)

    assert [option_letter(q("ltr"), i) for i in range(3)] == ["A", "B", "C"]
    assert [option_letter(q("rtl"), i) for i in range(3)] == ["أ", "ب", "ج"]
    assert option_letter(q("auto", "ما المصطلح؟"), 0) == "أ"
    assert option_letter(q("auto", "Which term?"), 0) == "A"
    assert option_letter(q("ltr"), 7) == "8"
