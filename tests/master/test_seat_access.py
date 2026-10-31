"""Only the browser holding a student's session token may read or change their exam."""

import pytest
from master.controllers.exam import ExamService
from master.controllers.packages import PackageImporter
from master.controllers.seat_access import COOKIE
from master.web.portal_app import create_portal_app

from tests.master.conftest import PASSWORDS, SEAT_ADDRESSES, client_for, make_package, pc_client


@pytest.fixture
async def wave_open(env):
    sealed = make_package()
    package_id = (await PackageImporter(env.runtime).import_package(sealed.data)).package_id
    await ExamService(env.runtime).open_wave(package_id, 1, sealed.codes[1])
    return package_id


def _other_device(env, seat: int):
    """Another browser that appears with the same PC's address (e.g. a spoofed address)."""
    return client_for(create_portal_app(env.runtime), SEAT_ADDRESSES[seat])


async def _state(client) -> str:
    return (await client.get("/api/portal/status")).json()["state"]


async def test_signing_in_binds_the_exam_to_this_browser(env, wave_open) -> None:
    pc = pc_client(env.runtime, SEAT_ADDRESSES[1])
    signed = await pc.post(
        "/api/portal/sign-in", json={"student_id": "s1", "password": PASSWORDS["s1"]}
    )
    cookie = signed.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/api/portal" in cookie
    assert (await pc.post("/api/portal/start")).json()["state"] == "started"

    intruder = _other_device(env, 1)
    status = (await intruder.get("/api/portal/status")).json()
    assert status["state"] == "sign_in_again" and "student_id" not in {
        k for k, v in status.items() if v
    }
    for method, path in (("GET", "/api/portal/exam"), ("POST", "/api/portal/submit")):
        refused = await intruder.request(method, path)
        assert (refused.status_code, refused.json()["signal"]) == (401, "sign_in_again"), path
    assert (await pc.get("/api/portal/exam")).status_code == 200  # the student carries on


async def test_signing_in_again_moves_the_exam_to_this_browser(env, wave_open) -> None:
    first = pc_client(env.runtime, SEAT_ADDRESSES[1])
    await first.post("/api/portal/sign-in", json={"student_id": "s1", "password": PASSWORDS["s1"]})
    await first.post("/api/portal/start")
    second = _other_device(env, 1)  # e.g. the browser lost its data and the student signs in again
    again = await second.post(
        "/api/portal/sign-in", json={"student_id": "s1", "password": PASSWORDS["s1"]}
    )
    assert again.status_code == 200 and (await second.get("/api/portal/exam")).status_code == 200
    assert await _state(first) == "sign_in_again"  # the old browser's token is no longer current


async def test_a_proctor_check_in_binds_the_first_browser_at_that_seat(env, wave_open) -> None:
    await ExamService(env.runtime).check_in(wave_open, "s3", 2)  # s3 has no password
    pc = pc_client(env.runtime, SEAT_ADDRESSES[2])
    assert await _state(pc) == "checked_in"  # this request binds the session to this browser
    assert await _state(_other_device(env, 2)) == "sign_in_again"
    assert (await pc.post("/api/portal/start")).json()["state"] == "started"


async def test_moving_or_reconnecting_rebinds_at_the_seat(env, wave_open) -> None:
    exam = ExamService(env.runtime)
    await exam.check_in(wave_open, "s3", 1)
    old = pc_client(env.runtime, SEAT_ADDRESSES[1])
    await old.post("/api/portal/start")
    await exam.move_seat(wave_open, "s3", 3)  # PC 1 failed
    new = pc_client(env.runtime, SEAT_ADDRESSES[3])
    assert (await new.get("/api/portal/exam")).status_code == 200  # binds on its first request
    copied = _other_device(env, 3)  # PC 1's old cookie, carried to PC 3: wrong seat and version
    copied.cookies.set(COOKIE, old.cookies.get(COOKIE), domain="master", path="/api/portal")
    assert (await copied.get("/api/portal/exam")).status_code == 401

    await exam.move_seat(wave_open, "s3", 3)  # "reconnect": the same seat, a fresh browser
    assert (await new.get("/api/portal/exam")).status_code == 200  # binds again
    assert (await _other_device(env, 3).get("/api/portal/exam")).status_code == 401
