"""`exam-tools simulate-students` over a real network socket: each simulated PC connects from its
own loopback address, as lab PCs do, to a real portal server (uvicorn)."""

import asyncio
import socket
from pathlib import Path

import uvicorn
from exam_tools.simulate import report, simulate
from master.controllers.exam import ExamService
from master.controllers.packages import PackageImporter
from master.web.portal_app import create_portal_app

from tests.master.conftest import (
    LAB_ID,
    T0,
    FakeClock,
    make_package,
    make_settings,
    migrate,
    runtime_for,
)

PCS = {1: "127.0.0.31", 2: "127.0.0.32", 3: "127.0.0.33"}


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def test_simulated_pcs_write_over_real_connections(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path, PORTAL_COOKIE_SECURE=False
    )  # plain http, like a lab without TLS
    settings.LAB_CONFIG_PATH.write_text(
        f"lab_id: {LAB_ID}\nseats:\n" + "".join(f"  {s}: {a}\n" for s, a in PCS.items())
    )
    await asyncio.to_thread(migrate, settings)
    runtime = runtime_for(settings, FakeClock(T0))
    sealed = make_package()
    package_id = (await PackageImporter(runtime).import_package(sealed.data)).package_id
    exam = ExamService(runtime)
    await exam.open_wave(package_id, 1, sealed.codes[1])
    for student in ("s1", "s2", "s3"):  # wave 1 of the test roster
        await exam.check_in(package_id, student)

    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(create_portal_app(runtime), host="127.0.0.1", port=port, log_level="error")
    )
    serving = asyncio.create_task(server.serve())
    try:
        while not server.started:
            await asyncio.sleep(0.05)
        runs = await simulate(f"http://127.0.0.1:{port}", PCS, abandon=1, seed=7)
    finally:
        server.should_exit = True
        await serving
        await runtime.db.close()

    text = report(runs)
    assert all(r.ok for r in runs), text
    assert sorted(r.final_state for r in runs) == ["started", "submitted", "submitted"]
    assert {r.student_id for r in runs} == {"s1", "s2", "s3"}  # each PC was its own seat
    assert "3 PCs" in text and "0 with problems" in text


async def test_a_simulated_student_can_sign_in_with_their_own_password(tmp_path: Path) -> None:
    """The load test's students sign in themselves (the password check is part of the load)."""
    import httpx
    from exam_tools.simulate import Behaviour, random_answer, run_student

    from tests.master.conftest import PASSWORDS

    settings = make_settings(tmp_path, PORTAL_COOKIE_SECURE=False)
    settings.LAB_CONFIG_PATH.write_text(f"lab_id: {LAB_ID}\nseats:\n  1: {PCS[1]}\n")
    await asyncio.to_thread(migrate, settings)
    runtime = runtime_for(settings, FakeClock(T0))
    sealed = make_package()
    package_id = (await PackageImporter(runtime).import_package(sealed.data)).package_id
    await ExamService(runtime).open_wave(package_id, 1, sealed.codes[1])

    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(create_portal_app(runtime), host="127.0.0.1", port=port, log_level="error")
    )
    serving = asyncio.create_task(server.serve())
    try:
        while not server.started:
            await asyncio.sleep(0.05)
        transport = httpx.AsyncHTTPTransport(local_address=PCS[1])
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}", transport=transport
        ) as client:
            import random

            rng = random.Random(1)
            run = await run_student(
                client,
                1,
                Behaviour.SUBMIT,
                lambda q: random_answer(q, rng),
                credentials=("s1", PASSWORDS["s1"]),
            )
    finally:
        server.should_exit = True
        await serving
        await runtime.db.close()
    assert run.ok and run.final_state == "submitted", run.errors
    assert run.student_id == "s1" and "POST /sign-in" in run.latencies
    assert len(run.latencies["PUT /answers/{id}"]) >= run.questions
