"""Monitoring on the master: a token-only listener, and counts that never name a student."""

import pytest
from httpx import ASGITransport, AsyncClient
from master.controllers.backup import backup_database
from master.controllers.exam import ExamService
from master.controllers.ops import master_ops
from master.controllers.packages import PackageImporter
from master.enums import SessionState
from master.metrics import MASTER, REGISTRY, metrics_app
from master.settings import Settings
from prometheus_client import generate_latest
from pydantic import ValidationError

from tests.master.conftest import PASSWORDS, SEAT_ADDRESSES, make_package, pc_client

TOKEN = "m" * 40


async def test_only_the_token_opens_the_listener() -> None:
    client = AsyncClient(transport=ASGITransport(app=metrics_app(TOKEN)), base_url="http://m")
    assert (await client.get("/metrics")).status_code == 401
    assert (
        await client.get("/metrics", headers={"Authorization": f"Bearer {TOKEN}"})
    ).status_code == 200


def test_a_metrics_port_needs_a_token(env) -> None:
    with pytest.raises(ValidationError, match="METRICS_TOKEN"):
        Settings(**{**env.settings.model_dump(), "METRICS_PORT": 9201, "METRICS_TOKEN": None})


async def test_running_wave_counts_and_backup_age_are_published(env) -> None:
    sealed = make_package()
    package_id = (await PackageImporter(env.runtime).import_package(sealed.data)).package_id
    await ExamService(env.runtime).open_wave(package_id, 1, sealed.codes[1])
    pc = pc_client(env.runtime, SEAT_ADDRESSES[1])
    await pc.post("/api/portal/sign-in", json={"student_id": "s1", "password": PASSWORDS["s1"]})
    await pc.post("/api/portal/start")
    await backup_database(
        env.settings.sqlite_path, env.settings.backup_dir, env.runtime.clock.now()
    )

    MASTER.runtime, MASTER.ops = env.runtime, await master_ops(env.runtime)
    try:
        assert MASTER.ops.running_waves == 1
        assert MASTER.ops.sessions[SessionState.STARTED] == 1
        text = generate_latest(REGISTRY).decode()
    finally:
        MASTER.runtime = MASTER.ops = None
    assert 'momtahan_master_students{state="started"} 1.0' in text
    assert "momtahan_master_last_backup_timestamp_seconds" in text
    assert 'listener="portal",method="POST",route="/api/portal/start"' in text
    assert "s1" not in text.replace("process_", "")  # no student IDs anywhere
