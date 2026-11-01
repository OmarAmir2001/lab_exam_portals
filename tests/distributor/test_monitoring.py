"""Monitoring: the metrics listener answers only its token, labels requests by route template
(never a raw path with IDs in it), and publishes the labs' health without naming a student."""

from datetime import UTC, datetime, timedelta

import pytest
from distributor.controllers.ops import ops_snapshot
from distributor.metrics import OPS, REGISTRY, metrics_app
from distributor.settings import Settings
from distributor.web.app import create_web_app, refresh_ops
from httpx import ASGITransport, AsyncClient
from prometheus_client import generate_latest
from pydantic import ValidationError

from tests.distributor.conftest import make_client
from tests.distributor.test_sync_api import LIST, _published, _signed, _sync_client

TOKEN = "t" * 40


def _metrics_client(token: str = TOKEN) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=metrics_app(token)), base_url="http://m")


async def test_the_listener_answers_only_its_token() -> None:
    client = _metrics_client()
    assert (await client.get("/metrics")).status_code == 401
    wrong = await client.get("/metrics", headers={"Authorization": "Bearer " + "x" * 40})
    assert wrong.status_code == 401
    ok = await client.get("/metrics", headers={"Authorization": f"Bearer {TOKEN}"})
    assert ok.status_code == 200 and "process_" in ok.text
    assert (await client.get("/", headers={"Authorization": f"Bearer {TOKEN}"})).status_code == 404


def test_a_metrics_port_without_a_token_refuses_to_start(settings: Settings) -> None:
    with pytest.raises(ValidationError, match="METRICS_TOKEN"):
        Settings(**{**settings.model_dump(), "WEB_METRICS_PORT": 9101, "METRICS_TOKEN": None})
    with pytest.raises(ValidationError):  # too short to be a secret
        Settings(**{**settings.model_dump(), "WEB_METRICS_PORT": 9101, "METRICS_TOKEN": "short"})


async def test_requests_are_counted_by_route_template(db, settings) -> None:
    app = create_web_app(settings)
    app.state.db = db
    client = await make_client(app)
    await client.get("/results/some-secret-exam-id")  # redirected to sign-in
    text = generate_latest(REGISTRY).decode()
    assert 'route="/results/{exam_id}"' in text
    assert "some-secret-exam-id" not in text


async def test_labs_last_contact_and_overdue_waves_are_published(db, settings) -> None:
    await _published(db, settings)
    client = await _sync_client(db, settings)
    before = datetime.now(UTC)
    assert (await client.get(LIST, headers=_signed("lab-a", LIST))).status_code == 200

    async with db.sessionmaker() as session:
        snap = await ops_snapshot(session, datetime.now(UTC), timedelta(minutes=15))
    labs = {lab.lab_id: lab for lab in snap.labs}
    assert labs["lab-a"].last_contact is not None and labs["lab-a"].last_contact >= before
    assert labs["lab-b"].last_contact is None  # never called in

    async with db.sessionmaker() as session:  # long after the exam window, no results came
        later = await ops_snapshot(session, datetime.now(UTC) + timedelta(days=60), timedelta(1))
    assert later.overdue_waves.get("cs101-mid", 0) >= 1

    app = create_web_app(settings)
    app.state.db = db
    await refresh_ops(app, settings)
    text = generate_latest(REGISTRY).decode()
    assert 'momtahan_lab_last_contact_timestamp_seconds{lab="lab-a"}' in text
    assert 'momtahan_lab_enrolled{lab="lab-b"} 1.0' in text
    OPS.snapshot = None
