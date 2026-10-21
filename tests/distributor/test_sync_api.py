"""The master-facing API: signed requests, per-lab visibility, replay and rate limits, mTLS."""

import asyncio
import socket
import ssl
import threading
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import uvicorn
from distributor.controllers.exams import ExamController
from distributor.controllers.labs import LabController
from distributor.serve import sync_tls_context
from distributor.sync.app import create_sync_app
from exam_core.sync_auth import HEADER_NAME, sign_request
from exam_core.tls import mtls_client_context
from exam_tools.ca import CA_CERT_FILE, CRL_FILE, CertificateAuthority, CertKind, RevocationReason

from tests.conftest import issue
from tests.distributor.conftest import make_client
from tests.distributor.test_exams_packages import (
    DISTRIBUTOR,
    LABS,
    RULES,
    _bank_and_recipe,
    _exam,
    _labs,
)

LIST = "/api/v1/sync/packages"


async def _published(db, settings) -> None:
    await _bank_and_recipe(db, settings, RULES)
    await _labs(db)
    await _exam(db, settings)
    async with db.sessionmaker() as session:
        await ExamController(session, settings).build_packages("cs101-mid", DISTRIBUTOR, "t")
    async with db.sessionmaker() as session:
        await ExamController(session, settings).publish("cs101-mid", "t")


async def _sync_client(db, settings):
    app = create_sync_app(settings)
    app.state.db = db
    return await make_client(app)


def _signed(lab: str, path: str, method: str = "GET") -> dict[str, str]:
    header = sign_request(LABS[lab], method=method, path=path, body=b"", now=datetime.now(UTC))
    return {HEADER_NAME: header}


async def test_lab_sees_and_downloads_only_its_packages(db, settings) -> None:
    await _published(db, settings)
    client = await _sync_client(db, settings)
    listing = await client.get(LIST, headers=_signed("lab-a", LIST))
    assert listing.status_code == 200
    packages = listing.json()["packages"]
    assert len(packages) == 1 and packages[0]["exam_id"] == "cs101-mid"

    path = f"{LIST}/{packages[0]['package_id']}"
    download = await client.get(path, headers=_signed("lab-a", path))
    assert download.status_code == 200 and len(download.content) == packages[0]["size"]

    as_b = await client.get(path, headers=_signed("lab-b", path))  # lab-a's package
    assert as_b.status_code == 404


async def test_unsigned_replayed_and_wrong_path_requests_are_refused(db, settings) -> None:
    await _published(db, settings)
    client = await _sync_client(db, settings)
    assert (await client.get(LIST)).status_code == 401
    headers = _signed("lab-a", LIST)
    assert (await client.get(LIST, headers=headers)).status_code == 200
    replay = await client.get(LIST, headers=headers)
    assert replay.status_code == 401 and replay.json() == {"signal": "sync_replayed"}
    other_path = await client.get(f"{LIST}/{'0' * 32}", headers=_signed("lab-a", LIST))
    assert other_path.status_code == 401


async def test_revoked_lab_and_rate_limit(db, settings) -> None:
    await _published(db, settings)
    settings.SYNC_RATE_LIMIT_PER_MINUTE = 2
    client = await _sync_client(db, settings)
    for _ in range(2):
        assert (await client.get(LIST, headers=_signed("lab-a", LIST))).status_code == 200
    limited = await client.get(LIST, headers=_signed("lab-a", LIST))
    assert limited.status_code == 429

    async with db.sessionmaker() as session:
        await LabController(session).revoke("lab-b", "t")
    assert (await client.get(LIST, headers=_signed("lab-b", LIST))).status_code == 401


async def test_unpublished_packages_are_not_listed(db, settings) -> None:
    await _bank_and_recipe(db, settings, RULES)
    await _labs(db)
    await _exam(db, settings)
    async with db.sessionmaker() as session:
        await ExamController(session, settings).build_packages("cs101-mid", DISTRIBUTOR, "t")
    client = await _sync_client(db, settings)
    assert (await client.get(LIST, headers=_signed("lab-a", LIST))).json()["packages"] == []


# ---- over real mutual TLS -----------------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def pki(tmp_path: Path, tool_settings):
    ca = CertificateAuthority.initialize(tmp_path / "ca", tool_settings)
    server = issue(ca, tmp_path / "server", CertKind.SERVER, "distributor", ips=["127.0.0.1"])
    lab = issue(ca, tmp_path / "lab", CertKind.LAB_CLIENT, "lab-a")
    return {"ca": ca, "dir": tmp_path, "server": server, "lab": lab}


class SyncServer:
    """The real sync listener (uvicorn + our mTLS context) on a free localhost port."""

    def __init__(self, settings) -> None:
        self.settings = settings
        self.port = _free_port()
        self.server: uvicorn.Server | None = None
        self.thread: threading.Thread | None = None

    async def __aenter__(self) -> str:
        context = sync_tls_context(self.settings)  # reads the CRL now, as at startup
        config = uvicorn.Config(
            create_sync_app(self.settings),
            host="127.0.0.1",
            port=self.port,
            log_level="warning",
            ssl_context_factory=lambda _c, _d: context,
        )
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        for _ in range(200):
            if self.server.started:
                break
            await asyncio.sleep(0.025)
        return f"https://127.0.0.1:{self.port}"

    async def __aexit__(self, *exc: object) -> None:
        assert self.server is not None and self.thread is not None
        self.server.should_exit = True
        await asyncio.to_thread(self.thread.join, 5)


def _client_without_cert(ca_dir: Path) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cafile=ca_dir / CA_CERT_FILE)
    return ctx


async def test_pull_over_mutual_tls_and_revoked_cert_is_refused(db, settings, pki) -> None:
    await _published(db, settings)
    (cert, key, _), ca_dir = pki["server"], pki["dir"] / "ca"
    settings.SYNC_TLS_CERT, settings.SYNC_TLS_KEY = cert, key
    settings.SYNC_TLS_CA, settings.SYNC_TLS_CRL = ca_dir / CA_CERT_FILE, ca_dir / CRL_FILE
    lab_cert, lab_key, lab_serial = pki["lab"]
    lab_ctx = mtls_client_context(cert=lab_cert, key=lab_key, ca_cert=ca_dir / CA_CERT_FILE)

    async with SyncServer(settings) as base:
        async with httpx.AsyncClient(verify=lab_ctx) as client:
            ok = await client.get(base + LIST, headers=_signed("lab-a", LIST))
            assert ok.status_code == 200 and len(ok.json()["packages"]) == 1
        async with httpx.AsyncClient(verify=_client_without_cert(ca_dir)) as client:
            with pytest.raises(httpx.HTTPError):  # no client certificate: handshake refused
                await client.get(base + LIST, headers=_signed("lab-a", LIST))

    pki["ca"].revoke(lab_serial, RevocationReason.KEY_COMPROMISE)
    restarted = SyncServer(settings)  # a restart picks up the new CRL
    async with restarted as base, httpx.AsyncClient(verify=lab_ctx) as client:
        with pytest.raises(httpx.HTTPError):
            await client.get(base + LIST, headers=_signed("lab-a", LIST))
