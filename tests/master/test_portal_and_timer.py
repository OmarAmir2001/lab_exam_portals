"""The student portal against the master: timer, autosave, locking, restart, sealing."""

from datetime import timedelta

import pytest
from exam_core.questions import McqAnswer, TrueFalseAnswer
from exam_core.results import SessionStatus, open_results
from master.controllers.clock import ClockKeeper, start_clock
from master.controllers.exam import ExamService
from master.controllers.packages import PackageImporter
from master.db import open_database
from master.enums import WaveState
from master.models.repositories import OutboxRepo, WaveRepo
from master.signals import Signal, SignalError
from master.web.portal_app import create_portal_app

from tests.master.conftest import (
    DISTRIBUTOR,
    DURATION,
    LAB,
    SEAT_ADDRESSES,
    client_for,
    make_package,
    pc_client,
    runtime_for,
)


async def _ready(env, *, open_wave: bool = True):
    sealed = make_package()
    package_id = (await PackageImporter(env.runtime).import_package(sealed.data)).package_id
    if open_wave:
        await ExamService(env.runtime).open_wave(package_id, 1, sealed.codes[1])
    return package_id, sealed


def _portal(env, seat: int):
    return pc_client(env.runtime, SEAT_ADDRESSES[seat])


async def _put(client, question, seq, answer):
    return await client.put(
        f"/api/portal/answers/{question['id']}", json={"seq": seq, "answer": answer}
    )


def _answer_for(question) -> dict:
    if question["type"] == "mcq":
        return McqAnswer(selected_option_ids=(question["options"][0]["id"],)).model_dump(
            mode="json"
        )
    return TrueFalseAnswer(value=True).model_dump(mode="json")


async def test_unknown_pcs_are_refused(env) -> None:
    app = create_portal_app(env.runtime)
    response = await client_for(app, "10.0.0.250").get("/api/portal/status")
    assert response.status_code == 403 and response.json() == {"signal": "wrong_seat"}


async def test_full_student_journey(env) -> None:
    package_id, sealed = await _ready(env, open_wave=False)
    portal = _portal(env, 1)
    assert (await portal.get("/api/portal/status")).json()["state"] == "idle"

    await ExamService(env.runtime).check_in(package_id, "s1", seat=1)
    status = (await portal.get("/api/portal/status")).json()
    assert (status["state"], status["student_name"]) == ("checked_in", "طالب أول")
    early = await portal.post("/api/portal/start")
    assert early.status_code == 409 and early.json()["signal"] == "wave_not_open"
    not_yet = await portal.get("/api/portal/exam")
    assert not_yet.status_code == 409 and not_yet.json()["signal"] == "not_started"

    await ExamService(env.runtime).open_wave(package_id, 1, sealed.codes[1])
    assert (await portal.post("/api/portal/start")).json()["state"] == "started"
    paper = (await portal.get("/api/portal/exam")).json()
    for n, q in enumerate(paper["questions"], start=1):
        assert (await _put(portal, q, n, _answer_for(q))).json()["signal"] == "saved"
    done = (await portal.post("/api/portal/submit")).json()
    assert done["state"] == "submitted"
    assert (await portal.post("/api/portal/submit")).json()["state"] == "submitted"  # idempotent
    after = await _put(portal, paper["questions"][0], 9, _answer_for(paper["questions"][0]))
    assert after.status_code == 409 and after.json()["signal"] == "already_finished"
    again = await portal.post("/api/portal/start")
    assert again.status_code == 409 and again.json()["signal"] == "already_finished"


async def test_answers_timer_grace_and_lock(env) -> None:
    package_id, _ = await _ready(env)
    await ExamService(env.runtime).check_in(package_id, "s1")
    portal = _portal(env, 1)
    started = (await portal.post("/api/portal/start")).json()
    assert started["state"] == "started" and started["remaining_ms"] == DURATION * 1000
    paper = (await portal.get("/api/portal/exam")).json()
    assert len(paper["questions"]) == 2
    again = (await portal.post("/api/portal/start")).json()  # double tap: same session
    assert again["deadline"] == started["deadline"]
    assert (await portal.get("/api/portal/exam")).json()["questions"] == paper["questions"]

    q = paper["questions"][0]
    first = await _put(portal, q, 2, _answer_for(q))
    assert first.json()["signal"] == "saved"
    older = await _put(portal, q, 1, _answer_for(q))  # arrives late: ignored
    assert older.status_code == 200 and older.json()["signal"] == "stale"
    retry = await _put(portal, q, 2, _answer_for(q))  # the same write retried
    assert retry.json()["signal"] == "stale"
    assert (await portal.get("/api/portal/exam")).json()["answers"][q["id"]]["seq"] == 2

    bogus = await portal.put(
        f"/api/portal/answers/{q['id']}",
        json={"seq": 3, "answer": {"type": "mcq", "selected_option_ids": ["ffffffffffff"]}},
    )
    assert bogus.status_code == 422
    missing = await portal.put(
        "/api/portal/answers/nope", json={"seq": 4, "answer": _answer_for(q)}
    )
    assert missing.status_code == 404
    junk = await portal.put(
        f"/api/portal/answers/{q['id']}",
        content=b"{not json",
        headers={"content-type": "application/json"},
    )
    assert junk.status_code == 422

    env.clock.advance(DURATION + 3)  # past the deadline, inside the 5 s grace
    in_grace = await _put(portal, q, 5, _answer_for(q))
    assert in_grace.json()["signal"] == "saved" and in_grace.json()["remaining_ms"] == 0
    env.clock.advance(3)  # past the grace
    late = await _put(portal, q, 6, _answer_for(q))
    assert late.status_code == 409 and late.json()["signal"] == "time_up"
    assert (await portal.get("/api/portal/status")).json()["state"] == "locked_by_timeout"


async def test_changing_the_system_clock_gives_no_extra_time(env) -> None:
    package_id, _ = await _ready(env)
    await ExamService(env.runtime).check_in(package_id, "s1")
    portal = _portal(env, 1)
    await portal.post("/api/portal/start")
    env.clock.advance(600)
    before = (await portal.get("/api/portal/time")).json()["remaining_ms"]
    env.clock.wall_value -= timedelta(hours=2)  # the system clock is set back two hours
    after = (await portal.get("/api/portal/time")).json()["remaining_ms"]
    assert before == after == 300_000


async def test_a_frozen_pc_is_locked_by_the_sweep(env) -> None:
    package_id, _ = await _ready(env)
    exam = ExamService(env.runtime)
    await exam.check_in(package_id, "s1")
    await _portal(env, 1).post("/api/portal/start")
    env.clock.advance(DURATION + 6)
    assert await exam.sweep_timeouts() == 1  # nobody touched the PC; the master locks it
    status = (await _portal(env, 1).get("/api/portal/status")).json()
    assert status["state"] == "locked_by_timeout"


async def test_restart_mid_wave_loses_nothing_and_clock_set_back_gives_nothing(env) -> None:
    package_id, sealed = await _ready(env)
    exam = ExamService(env.runtime)
    for student, seat in (("s1", 1), ("s2", 2)):
        await exam.check_in(package_id, student, seat)
    portal = _portal(env, 1)
    await portal.post("/api/portal/start")
    paper = (await portal.get("/api/portal/exam")).json()
    q = paper["questions"][0]
    await _put(portal, q, 1, _answer_for(q))
    env.clock.advance(300)
    await ClockKeeper(env.runtime.db, env.runtime.clock, timedelta(seconds=2)).tick()

    # crash; the system clock comes back 10 minutes behind
    await env.runtime.db.close()
    env.clock.wall_value -= timedelta(minutes=10)
    db = open_database(env.settings.sqlite_path)
    floor_clock = await start_clock(
        db, timedelta(seconds=env.settings.TICK_SECONDS), wall=env.clock.wall
    )
    await db.close()
    assert floor_clock.started_behind_floor
    floor = floor_clock.now()
    env.runtime = runtime_for(env.settings, env.clock, floor=floor - timedelta(seconds=2))

    portal = _portal(env, 1)
    resumed = (await portal.get("/api/portal/exam")).json()
    assert resumed["questions"] == paper["questions"]
    assert resumed["answers"][q["id"]]["seq"] == 1
    assert resumed["remaining_ms"] <= 600_000  # never more than before the crash

    newcomer = await _portal(env, 2).post("/api/portal/start")
    assert newcomer.status_code == 503 and newcomer.json()["signal"] == "wave_needs_code"
    await ExamService(env.runtime).open_wave(package_id, 1, sealed.codes[1])  # proctor re-enters
    assert (await _portal(env, 2).post("/api/portal/start")).json()["state"] == "started"


async def test_check_in_rules(env) -> None:
    package_id, _ = await _ready(env)
    exam = ExamService(env.runtime)
    with pytest.raises(SignalError) as exc:
        await exam.check_in(package_id, "nobody")
    assert exc.value.signal is Signal.NOT_ON_ROSTER
    first = await exam.check_in(package_id, "s1")
    assert (await exam.check_in(package_id, "s1")).id == first.id  # a second scan: no change
    with pytest.raises(SignalError) as exc:
        await exam.check_in(package_id, "s2", seat=first.seat)
    assert exc.value.signal is Signal.SEAT_TAKEN
    with pytest.raises(SignalError) as exc:
        await exam.check_in(package_id, "s2", seat=77)
    assert exc.value.signal is Signal.UNKNOWN_SEAT
    await exam.add_to_roster(package_id, "late1", "Late Student", 1)
    with pytest.raises(SignalError) as exc:
        await exam.add_to_roster(package_id, "late1", "Again", 1)
    assert exc.value.signal is Signal.ALREADY_ON_ROSTER
    await exam.close_wave(package_id, 1)
    with pytest.raises(SignalError) as exc:
        await exam.check_in(package_id, "s3")
    assert exc.value.signal is Signal.WAVE_STATE


async def test_moving_seats_keeps_the_remaining_time(env) -> None:
    package_id, _ = await _ready(env)
    exam = ExamService(env.runtime)
    await exam.check_in(package_id, "s1", seat=1)
    deadline = (await _portal(env, 1).post("/api/portal/start")).json()["deadline"]
    env.clock.advance(120)
    await exam.move_seat(package_id, "s1", 3)
    status = (await _portal(env, 3).get("/api/portal/status")).json()
    assert status["state"] == "started" and status["deadline"] == deadline
    assert (await _portal(env, 1).get("/api/portal/status")).json()["state"] == "idle"


async def test_sealing_produces_results_only_the_distributor_can_read(env) -> None:
    package_id, _ = await _ready(env)
    exam = ExamService(env.runtime)
    await exam.add_to_roster(package_id, "late1", "Late Student", 1)
    for student, seat in (("s1", 1), ("s2", 2), ("late1", 3)):
        await exam.check_in(package_id, student, seat)
    p1 = _portal(env, 1)
    await p1.post("/api/portal/start")
    paper = (await p1.get("/api/portal/exam")).json()
    for n, q in enumerate(paper["questions"], start=1):
        await _put(p1, q, n, _answer_for(q))
    await p1.post("/api/portal/submit")
    await _portal(env, 2).post("/api/portal/start")  # s2 starts and runs out of time

    with pytest.raises(SignalError) as exc:
        await exam.seal_wave(package_id, 1)
    assert exc.value.signal is Signal.WAVE_STATE  # close first
    await exam.close_wave(package_id, 1)
    with pytest.raises(SignalError) as exc:
        await exam.seal_wave(package_id, 1)
    assert exc.value.signal is Signal.STUDENTS_STILL_WRITING
    env.clock.advance(DURATION + 6)
    results_id = await exam.seal_wave(package_id, 1)

    async with env.runtime.db.reader() as session:
        item = await OutboxRepo(session).get(results_id)
        wave = await WaveRepo(session).get(package_id, 1)
    assert wave.state is WaveState.SEALED and item.acknowledged_at is None
    header, payload = open_results(
        item.data, lab_key=LAB.public(), distributor_keys=DISTRIBUTOR, max_bytes=10**7
    )
    assert header.results_id == results_id
    assert payload.counts.model_dump() == {
        "roster": 4,
        "checked_in": 3,
        "submitted": 1,
        "locked_by_timeout": 1,
    }
    by_id = {s.student_id: s for s in payload.students}
    assert by_id["s1"].status is SessionStatus.SUBMITTED
    assert set(by_id["s1"].answers) == {q["id"] for q in paper["questions"]}
    assert [s.question_id for s in by_id["s1"].seen] == [q["id"] for q in paper["questions"]]
    assert by_id["s2"].status is SessionStatus.LOCKED_BY_TIMEOUT
    assert by_id["late1"].status is SessionStatus.CHECKED_IN and by_id["late1"].added_at_desk
    assert by_id["s3"].status is SessionStatus.ABSENT
    assert any("wave_opened" in e for e in payload.events)
    assert (package_id, 1) not in env.runtime.pools  # the pool is dropped once sealed
