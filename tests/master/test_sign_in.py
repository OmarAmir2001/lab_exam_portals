"""Students sign in at any approved PC with their ID and exam password (no proctor typing)."""

import re

import pytest
from master.controllers.exam import ExamService
from master.controllers.packages import PackageImporter
from master.web.portal_app import create_portal_app

from tests.master.conftest import PASSWORDS, SEAT_ADDRESSES, client_for, make_package


@pytest.fixture
async def wave_open(env):
    sealed = make_package()
    package_id = (await PackageImporter(env.runtime).import_package(sealed.data)).package_id
    await ExamService(env.runtime).open_wave(package_id, 1, sealed.codes[1])
    return package_id, sealed


def _pc(env, seat: int):
    return client_for(create_portal_app(env.runtime), SEAT_ADDRESSES[seat])


async def _sign_in(env, seat: int, student_id: str, password: str):
    response = await _pc(env, seat).post(
        "/api/portal/sign-in", json={"student_id": student_id, "password": password}
    )
    return response.status_code, response.json()


async def test_a_student_signs_in_at_any_free_pc_and_that_pc_is_their_seat(env, wave_open) -> None:
    code, status = await _sign_in(env, 3, "s1", "abcd efgh")  # forgiving to type
    assert code == 200
    assert (status["state"], status["student_id"], status["seat"]) == ("checked_in", "s1", 3)
    started = await _pc(env, 3).post("/api/portal/start")
    assert started.json()["state"] == "started"


async def test_a_provided_password_must_match_exactly(env, wave_open) -> None:
    assert (await _sign_in(env, 1, "s2", "sun-flower 7"))[0] == 401
    assert (await _sign_in(env, 1, "s2", PASSWORDS["s2"]))[0] == 200


async def test_wrong_password_unknown_id_and_bad_id_look_the_same(env, wave_open) -> None:
    for student_id, password in (("s1", "nope"), ("nobody", "x"), ("<script>", "x"), ("s1", "")):
        code, body = await _sign_in(env, 1, student_id, password)
        assert (code, body) == (401, {"signal": "wrong_credentials"}), student_id


async def test_one_student_one_pc(env, wave_open) -> None:
    assert (await _sign_in(env, 1, "s1", PASSWORDS["s1"]))[0] == 200
    again = await _sign_in(env, 1, "s1", PASSWORDS["s1"])  # a double click: same answer
    assert again[0] == 200 and again[1]["seat"] == 1
    code, body = await _sign_in(env, 2, "s1", PASSWORDS["s1"])  # same student, another PC
    assert (code, body["signal"]) == (409, "already_signed_in")
    code, body = await _sign_in(env, 1, "s2", PASSWORDS["s2"])  # someone else, a taken PC
    assert (code, body["signal"]) == (409, "seat_taken")


async def test_wave_not_open_is_told_only_after_the_right_password(env, wave_open) -> None:
    assert await _sign_in(env, 1, "s4", "WRONG-PASS") == (401, {"signal": "wrong_credentials"})
    code, body = await _sign_in(env, 1, "s4", PASSWORDS["s4"])  # wave 2 isn't open
    assert (code, body["signal"]) == (409, "wave_not_open")


async def test_without_a_password_the_proctor_checks_the_student_in(env, wave_open) -> None:
    code, body = await _sign_in(env, 1, "s3", "anything")
    assert (code, body["signal"]) == (401, "wrong_credentials")  # same answer as a wrong one
    package_id, _ = wave_open
    await ExamService(env.runtime).check_in(package_id, "s3", 1)
    assert (await _pc(env, 1).get("/api/portal/status")).json()["student_id"] == "s3"


async def test_guessing_is_stopped_and_the_proctor_can_still_check_in(env, wave_open) -> None:
    for _ in range(env.settings.SIGN_IN_MAX_FAILURES):
        await _sign_in(env, 1, "s1", "guess")
    code, body = await _sign_in(env, 2, "s1", PASSWORDS["s1"])  # even the right one, for now
    assert (code, body["signal"]) == (429, "too_many_attempts")
    env.clock.advance(env.settings.SIGN_IN_LOCK_MINUTES * 60 + 1)
    assert (await _sign_in(env, 2, "s1", PASSWORDS["s1"]))[0] == 200

    for i in range(env.settings.SIGN_IN_MAX_FAILURES_PER_PC):  # one PC trying many IDs
        await _sign_in(env, 3, f"zz{i}", "guess")
    code, body = await _sign_in(env, 3, "s2", PASSWORDS["s2"])
    assert (code, body["signal"]) == (429, "too_many_attempts")
    package_id, _ = wave_open
    await ExamService(env.runtime).check_in(package_id, "s2", 3)  # the proctor overrides


async def test_the_master_never_shows_or_sends_students_passwords(env, wave_open) -> None:
    """The master holds only password hashes (from the package) and offers no way to see or
    download them: not on the proctor screen, not to PCs, not in the results it sends back."""
    import json

    from exam_core.results import open_results
    from master.models.repositories import OutboxRepo
    from master.web.admin_app import create_admin_app

    from tests.master.conftest import DISTRIBUTOR, LAB, PROCTOR

    package_id, _ = wave_open
    leaks = ("$argon2id", "password_hash", *PASSWORDS.values())
    await _sign_in(env, 1, "s1", PASSWORDS["s1"])

    admin = client_for(create_admin_app(env.runtime), PROCTOR)
    for path in ("/", "/pcs", f"/live/{package_id}/1", f"/?w={package_id}:1"):
        page = await admin.get(path)
        assert page.status_code == 200, path
        assert not any(leak in page.text for leak in leaks), path
        actions = re.findall(r'(?:href|action)="([^"]*)"', page.text)
        assert not [a for a in actions if "password" in a.lower()], path  # no way to get them
    status = (await _pc(env, 1).get("/api/portal/status")).text
    assert not any(leak in status for leak in leaks)

    exam = ExamService(env.runtime)
    await _pc(env, 1).post("/api/portal/submit")
    await exam.close_wave(package_id, 1)
    results_id = await exam.seal_wave(package_id, 1)
    async with env.runtime.db.reader() as session:
        sealed = (await OutboxRepo(session).get(results_id)).data
    _, opened = open_results(
        sealed, lab_key=LAB.public(), distributor_keys=DISTRIBUTOR, max_bytes=10_000_000
    )
    payload = json.dumps(opened.model_dump(mode="json"))
    assert not any(leak in payload for leak in leaks)


async def test_rolling_waves_reuse_each_pc_as_soon_as_its_student_finishes(env, wave_open) -> None:
    """Close wave 1 (no new starts) and open wave 2 while wave 1's last students still write;
    each PC takes a wave-2 student a minute after its own student finishes."""
    from master.signals import SignalError
    from master.web.admin_app import create_admin_app

    from tests.master.conftest import PROCTOR

    package_id, sealed = wave_open
    exam = ExamService(env.runtime)
    await _sign_in(env, 1, "s1", PASSWORDS["s1"])
    await _pc(env, 1).post("/api/portal/start")
    await _sign_in(env, 2, "s2", PASSWORDS["s2"])
    await _pc(env, 2).post("/api/portal/start")  # s2 keeps writing through what follows
    await _pc(env, 1).post("/api/portal/submit")

    with pytest.raises(SignalError, match="another_wave_running"):  # wave 1 still takes starts
        await exam.open_wave(package_id, 2, sealed.codes[2])
    await exam.close_wave(package_id, 1)
    await exam.open_wave(package_id, 2, sealed.codes[2])  # rolling: allowed now

    assert (await _pc(env, 1).get("/api/portal/status")).json()["state"] == "submitted"
    env.clock.advance(env.settings.SEAT_RELEASE_SECONDS)
    assert (await _pc(env, 1).get("/api/portal/status")).json()["state"] == "idle"

    with pytest.raises(SignalError, match="seat_taken"):  # PC 2: s2 of wave 1 is writing
        await exam.check_in(package_id, "s4", 2)
    assert (await _sign_in(env, 2, "s4", PASSWORDS["s4"]))[1]["signal"] == "seat_taken"
    code, body = await _sign_in(env, 1, "s4", PASSWORDS["s4"])  # PC 1 is free again
    assert (code, body["student_id"], body["wave"]) == (200, "s4", 2)

    page = await client_for(create_admin_app(env.runtime), PROCTOR).get(f"/?w={package_id}:2")
    assert 'In use · <span class="font-mono">cs101-mid</span> W1' in page.text  # PC 2

    with pytest.raises(SignalError, match="students_still_writing"):
        await exam.seal_wave(package_id, 1)
    await _pc(env, 2).post("/api/portal/submit")
    await exam.seal_wave(package_id, 1)  # while wave 2 runs
    assert (await _pc(env, 1).get("/api/portal/status")).json()["student_id"] == "s4"


async def test_a_pc_whose_student_ran_out_of_time_frees_up_too(env, wave_open) -> None:
    await _sign_in(env, 2, "s2", PASSWORDS["s2"])
    await _pc(env, 2).post("/api/portal/start")
    env.clock.advance(15 * 60 + env.settings.GRACE_SECONDS + 1)  # past the 15-minute deadline
    await _pc(env, 2).post("/api/portal/submit")  # too late: locked at the deadline
    assert (await _pc(env, 2).get("/api/portal/status")).json()["state"] == "locked_by_timeout"
    env.clock.advance(env.settings.SEAT_RELEASE_SECONDS)  # a minute after the deadline
    assert (await _pc(env, 2).get("/api/portal/status")).json()["state"] == "idle"
