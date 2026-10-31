"""The full loop over the sync API: publish -> pull -> run a wave -> seal -> push -> receipt."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from distributor.controllers.exams import ExamController
from distributor.controllers.labs import LabController
from distributor.models import tables as dt
from distributor.sync.app import create_sync_app
from exam_core.enums import QuestionType
from exam_core.questions import TrueFalseAnswer
from exam_core.recipe import RecipeRule
from master.controllers.exam import ExamService
from master.controllers.sync import DistributorClient, SyncWorker
from master.enums import WaveState
from master.models.repositories import OutboxRepo, WaveRepo
from sqlalchemy import select

from tests.distributor.helpers import roster_xlsx
from tests.distributor.test_exams_packages import _bank_and_recipe
from tests.master.conftest import DISTRIBUTOR, LAB, FakeClock, make_settings, migrate, runtime_for

LAB_ID = LAB.owner_id
RULES = (
    RecipeRule(type=QuestionType.MCQ, count=2),
    RecipeRule(type=QuestionType.TRUE_FALSE, count=1),
)


ROSTER = (("2026001", "طالب أول", 1), ("2026002", "B", 1))


async def _publish(
    db,
    settings,
    rules: tuple[RecipeRule, ...] = RULES,
    roster: tuple[tuple[str, str, int], ...] = ROSTER,
    valid_until: datetime | None = None,
) -> dict[int, str]:
    await _bank_and_recipe(db, settings, rules)
    async with db.sessionmaker() as session:
        labs = LabController(session)
        await labs.save_lab(LAB_ID, "Lab 2305", 3, "t")
        public = LAB.public()
        await labs.enroll(public, public.signing_fingerprint, public.encryption_fingerprint, "t")
    now = datetime.now(UTC)
    async with db.sessionmaker() as session:
        await ExamController(session, settings).create(
            exam_id="cs101-mid",
            subject_code="CS101",
            recipe_name="Midterm",
            title="CS101 Midterm",
            duration_seconds=600,
            valid_from=now - timedelta(hours=1),
            valid_until=valid_until or now + timedelta(days=1),
            lab_ids=[LAB_ID],
        )
    async with db.sessionmaker() as session:
        await ExamController(session, settings).import_roster(
            "cs101-mid", LAB_ID, roster_xlsx(list(roster)), "t"
        )
    async with db.sessionmaker() as session:
        await ExamController(session, settings).build_packages("cs101-mid", DISTRIBUTOR, "t")
    async with db.sessionmaker() as session:
        await ExamController(session, settings).publish("cs101-mid", "t")
    async with db.sessionmaker() as session:
        codes = await ExamController(session, settings).wave_codes("cs101-mid", "t")
    return {wave: code for _, wave, code in codes}


class Link(httpx.AsyncBaseTransport):
    """The network between master and distributor, which tests can cut or corrupt."""

    def __init__(self, app) -> None:
        self.inner = httpx.ASGITransport(app=app, client=("192.0.2.10", 443))
        self.down = False
        self.corrupt_downloads = False

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("link down", request=request)
        response = await self.inner.handle_async_request(request)
        if self.corrupt_downloads and request.url.path.count("/") == 5:
            body = bytearray(await response.aread())
            body[len(body) // 2] ^= 1
            return httpx.Response(
                response.status_code, headers=response.headers, content=bytes(body)
            )
        return response


@pytest.fixture
async def setup(db, settings, tmp_path: Path):
    codes = await _publish(db, settings)
    sync_app = create_sync_app(settings)
    sync_app.state.db = db
    sync_app.state.distributor_keys = DISTRIBUTOR
    link = Link(sync_app)
    master_settings = make_settings(tmp_path, DISTRIBUTOR_URL="http://distributor")
    await asyncio.to_thread(migrate, master_settings)
    clock = FakeClock(datetime.now(UTC))
    runtime = runtime_for(master_settings, clock)
    client = DistributorClient(runtime, transport=link)
    yield {
        "runtime": runtime,
        "worker": SyncWorker(runtime, client),
        "link": link,
        "codes": codes,
        "clock": clock,
        "db": db,
    }
    await client.close()
    await runtime.db.close()


async def _run_wave(runtime, codes) -> tuple[str, str]:
    exam = ExamService(runtime)
    overview = await exam.overview()
    package_id = overview[0]["package"].package_id
    await exam.open_wave(package_id, 1, codes[1])
    await exam.check_in(package_id, "2026001", 1)
    await exam.start(1)
    paper = await exam.paper(1)
    tf = next(q for q in paper["questions"] if q["type"] == "true_false")
    await exam.save_answer(1, tf["id"], 1, TrueFalseAnswer(value=True).model_dump(mode="json"))
    await exam.submit(1)
    return package_id, tf["id"]


async def test_full_loop_over_the_network(setup) -> None:
    runtime, worker = setup["runtime"], setup["worker"]
    report = await worker.run_once()
    assert len(report.imported) == 1 and not report.errors

    package_id, _ = await _run_wave(runtime, setup["codes"])
    paused = await worker.run_once()
    assert paused.paused  # nothing moves over the link while a wave runs

    exam = ExamService(runtime)
    await exam.close_wave(package_id, 1)
    results_id = await exam.seal_wave(package_id, 1)
    pushed = await worker.run_once()
    assert pushed.acknowledged == [results_id] and not pushed.errors
    async with runtime.db.reader() as session:
        assert (await WaveRepo(session).get(package_id, 1)).state is WaveState.ACKNOWLEDGED
        item = await OutboxRepo(session).get(results_id)
    async with setup["db"].sessionmaker() as session:
        stored = await session.scalar(
            select(dt.ResultsFile).where(dt.ResultsFile.results_id == results_id)
        )
    assert stored.payload["counts"] == {
        "roster": 2,
        "checked_in": 1,
        "submitted": 1,
        "locked_by_timeout": 0,
    }
    # the same file sent again (a retry after a lost reply): same receipt, stored once
    again = await worker.client.post("/api/v1/sync/results", item.data)
    assert again.status_code == 200
    import base64

    assert base64.b64decode(again.json()["receipt"]) == item.receipt


async def test_results_wait_in_the_outbox_while_the_link_is_down(setup) -> None:
    runtime, worker, link = setup["runtime"], setup["worker"], setup["link"]
    await worker.run_once()
    package_id, _ = await _run_wave(runtime, setup["codes"])
    exam = ExamService(runtime)
    await exam.close_wave(package_id, 1)
    results_id = await exam.seal_wave(package_id, 1)

    link.down = True
    failed = await worker.run_once()
    assert failed.errors and not failed.acknowledged
    async with runtime.db.reader() as session:
        item = await OutboxRepo(session).get(results_id)
        wave = await WaveRepo(session).get(package_id, 1)
    assert item.attempts == 1 and item.acknowledged_at is None and item.last_error
    assert wave.state is WaveState.EXPORTED
    assert (await worker.run_once()).acknowledged == []  # not due yet: backing off

    link.down = False
    setup["clock"].advance(15)  # past the first backoff (at most 10 s), within the 5 min skew
    assert (await worker.run_once()).acknowledged == [results_id]


async def test_a_corrupted_download_is_rejected(setup) -> None:
    setup["link"].corrupt_downloads = True
    report = await setup["worker"].run_once()
    assert report.imported == [] and "hash differs" in report.rejected[0]


async def test_a_refused_lab_gets_an_actionable_error(setup) -> None:
    """The demo trap: the lab's keys change while its master is still running."""
    async with setup["db"].sessionmaker() as session:
        await LabController(session).revoke("lab-2305", "test")
    report = await setup["worker"].run_once()
    assert report.errors == [report.errors[0]]
    message = report.errors[0]
    assert "401 sync_unauthorized" in message and "restart it" in message
    assert setup["runtime"].sync.last_error == message


async def test_link_down_message_is_plain(setup) -> None:
    setup["link"].down = True
    report = await setup["worker"].run_once()
    assert report.errors == [
        "pull: cannot reach the distributor: is it running, and is the link up?"
    ]


async def test_the_master_reports_its_pcs_and_waves_are_planned_on_them(setup) -> None:
    """The lab master's PC counts (Lab PCs page) reach the distributor on each sync."""
    from master.controllers.pcs import PcService
    from master.enums import PcStatus as MasterPcStatus

    runtime, worker = setup["runtime"], setup["worker"]
    service = PcService(runtime)
    await service.load()
    seats = sorted(runtime.lab.seats)
    await service.set_status(str(runtime.lab.seats[seats[0]]), MasterPcStatus.OUT_OF_SERVICE)
    report = await worker.run_once()
    assert not report.errors
    async with setup["db"].sessionmaker() as session:
        lab = await session.get(dt.Lab, LAB_ID)
    assert (lab.working_pcs, lab.out_of_service_pcs, lab.pending_pcs) == (len(seats) - 1, 1, 0)
    assert lab.pcs_reported_at is not None
    assert lab.capacity == len(seats) - 1  # waves are planned on the working PCs


async def test_a_student_signs_in_on_the_master_with_the_password_the_distributor_made(
    setup, settings
) -> None:
    runtime, worker = setup["runtime"], setup["worker"]
    await worker.run_once()
    async with setup["db"].sessionmaker() as session:
        _, data = await ExamController(session, settings).student_passwords_csv("cs101-mid", "t")
    passwords = {
        line.split(",")[0]: line.split(",")[-1]
        for line in data.decode("utf-8-sig").splitlines()[1:]
    }
    exam = ExamService(runtime)
    package_id = (await exam.overview())[0]["package"].package_id
    await exam.open_wave(package_id, 1, setup["codes"][1])
    status = await exam.sign_in(2, "2026001", passwords["2026001"])
    assert (status["state"], status["student_id"], status["seat"]) == ("checked_in", "2026001", 2)


async def test_proctors_from_the_coordinator_sign_in_at_their_lab_until_removed(
    setup, settings
) -> None:
    from distributor.controllers.admin import AdminController
    from distributor.enums import UserRole
    from distributor.models.repositories import UserRepo
    from distributor.security import Passwords
    from httpx import ASGITransport, AsyncClient
    from master.web.admin_app import create_admin_app

    from tests.master.conftest import PROCTOR

    password = "proctor-password-7"  # made up for the test
    async with setup["db"].sessionmaker() as session:
        admin = AdminController(session, settings, Passwords(settings))
        await admin.create_user(
            "coord", "amal.p", "Amal (proctor)", UserRole.PROCTOR, password, [LAB_ID]
        )
    runtime, worker = setup["runtime"], setup["worker"]
    report = await worker.run_once()
    assert not report.errors

    def station() -> AsyncClient:
        return AsyncClient(
            transport=ASGITransport(app=create_admin_app(runtime), client=(PROCTOR, 40000)),
            base_url="https://master",
        )

    proctor = station()
    signed = await proctor.post("/login", data={"username": "amal.p", "password": password})
    assert signed.status_code == 303 and (await proctor.get("/")).status_code == 200

    async with setup["db"].sessionmaker() as session:
        user = await UserRepo(session).by_username("amal.p")
    async with setup["db"].sessionmaker() as session:
        await AdminController(session, settings, Passwords(settings)).set_active(
            uuid.uuid4(),  # the coordinator (any other account)
            "coord",
            user.id,
            False,  # the coordinator removes access
        )
    await worker.run_once()
    assert (await proctor.get("/")).status_code == 303  # signed out at the lab too
    again = await station().post("/login", data={"username": "amal.p", "password": password})
    assert again.status_code == 401
