"""The master's own client pulls a package over real mutual TLS; a foreign certificate fails."""

import asyncio
from datetime import UTC, datetime
from pathlib import Path

from exam_tools.ca import CA_CERT_FILE, CRL_FILE, CertificateAuthority, CertKind
from master.controllers.sync import DistributorClient, SyncWorker

from tests.conftest import issue
from tests.distributor.test_sync_api import SyncServer
from tests.integration.test_master_distributor import _publish
from tests.master.conftest import FakeClock, make_settings, migrate, runtime_for


async def _master(tmp_path: Path, url: str, cert: Path, key: Path, ca: Path):
    settings = make_settings(
        tmp_path, DISTRIBUTOR_URL=url, SYNC_TLS_CERT=cert, SYNC_TLS_KEY=key, SYNC_TLS_CA=ca
    )
    await asyncio.to_thread(migrate, settings)
    runtime = runtime_for(settings, FakeClock(datetime.now(UTC)))
    return runtime, DistributorClient(runtime)


async def test_pull_over_mutual_tls(db, settings, pki, tmp_path: Path, tool_settings) -> None:
    await _publish(db, settings)
    ca_dir = pki["dir"] / "ca"
    (server_cert, server_key, _) = pki["server"]
    settings.SYNC_TLS_CERT, settings.SYNC_TLS_KEY = server_cert, server_key
    settings.SYNC_TLS_CA, settings.SYNC_TLS_CRL = ca_dir / CA_CERT_FILE, ca_dir / CRL_FILE
    lab_cert, lab_key, _ = issue(pki["ca"], tmp_path / "lab-2305", CertKind.LAB_CLIENT, "lab-2305")

    rogue_ca = CertificateAuthority.initialize(tmp_path / "rogue", tool_settings)
    rogue_cert, rogue_key, _ = issue(
        rogue_ca, tmp_path / "rogue-lab", CertKind.LAB_CLIENT, "lab-2305"
    )

    async with SyncServer(settings) as base:
        runtime, client = await _master(
            tmp_path / "m1", base, lab_cert, lab_key, ca_dir / CA_CERT_FILE
        )
        try:
            report = await SyncWorker(runtime, client).run_once()
            assert len(report.imported) == 1 and not report.errors
        finally:
            await client.close()
            await runtime.db.close()

        runtime, client = await _master(
            tmp_path / "m2", base, rogue_cert, rogue_key, ca_dir / CA_CERT_FILE
        )
        try:
            refused = await SyncWorker(runtime, client).run_once()
            assert refused.imported == [] and refused.errors
            assert runtime.sync.last_error
        finally:
            await client.close()
            await runtime.db.close()
