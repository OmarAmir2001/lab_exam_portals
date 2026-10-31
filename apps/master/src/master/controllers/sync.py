"""The sync worker: the master's only connection to the outside, always started by the master.

- Pull: list this lab's published packages, download new ones, import (verify or reject).
- Push: upload sealed results from the outbox; keep each until a signed receipt for exactly
  those bytes verifies.
- Never while a wave is running: an exam never depends on the link (brief §3.5).
- Idempotent and retried with exponential backoff; it is a long-lived task, not a
  per-request BackgroundTask, so it survives requests and resumes after a restart.
"""

import asyncio
import base64
import hashlib
import json
import logging
import random
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import httpx
from exam_core.results import ReceiptRejected, verify_receipt
from exam_core.sync_auth import HEADER_NAME, sign_request
from exam_core.tls import mtls_client_context

from master.controllers.packages import PackageImporter
from master.controllers.proctors import ProctorService, parse_proctor_list
from master.enums import EventKind, PcStatus, WaveState
from master.models.repositories import EventRepo, OutboxRepo, PackageRepo, WaveRepo
from master.runtime import Runtime

logger = logging.getLogger("master.sync")

PACKAGES_PATH = "/api/v1/sync/packages"
RESULTS_PATH = "/api/v1/sync/results"
LAB_STATUS_PATH = "/api/v1/sync/lab-status"
PROCTORS_PATH = "/api/v1/sync/proctors"
BASE_RETRY = timedelta(seconds=10)


class SyncUnavailable(RuntimeError):
    pass


_HINTS = {
    401: "the distributor does not accept this lab's signature or certificate: the lab was "
    "re-enrolled or revoked (in the demo: rebuilt while this master was running; restart it), "
    "or the clocks are more than 5 minutes apart",
    404: "not found at the distributor",
    413: "the file is larger than the distributor accepts",
    429: "too many requests; it will retry",
}


def describe_failure(exc: Exception) -> str:
    """A sentence a proctor can act on: what failed, the distributor's code, and why."""
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        try:
            signal = exc.response.json().get("signal", "")
        except ValueError:
            signal = ""
        hint = _HINTS.get(status, "the distributor had an internal error" if status >= 500 else "")
        return f"distributor answered {status} {signal}".strip() + (f": {hint}" if hint else "")
    if isinstance(exc, httpx.ConnectError):
        if "CERTIFICATE" in str(exc).upper() or "SSL" in str(exc).upper():
            return "secure connection refused: certificate not trusted, revoked or for another CA"
        return "cannot reach the distributor: is it running, and is the link up?"
    if isinstance(exc, httpx.TimeoutException):
        return "the distributor did not answer in time"
    return f"{type(exc).__name__}: {exc}"[:300]


@dataclass
class SyncReport:
    paused: bool = False
    imported: list[str] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    acknowledged: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def backoff(attempts: int, cap: timedelta) -> timedelta:
    """10 s, 20 s, 40 s ... up to `cap`, with jitter so masters don't retry in lockstep."""
    delay = min(BASE_RETRY * (2 ** max(attempts - 1, 0)), cap)
    return delay * random.uniform(0.5, 1.0)  # noqa: S311 - jitter, not security


class DistributorClient:
    """HTTPS with this lab's client certificate; every request signed with the master's key."""

    def __init__(self, runtime: Runtime, transport: httpx.AsyncBaseTransport | None = None) -> None:
        settings = runtime.settings
        if not settings.sync_enabled:
            raise SyncUnavailable("no DISTRIBUTOR_URL: this lab has no link")
        verify: Any = True
        if transport is None:
            if not (settings.SYNC_TLS_CERT and settings.SYNC_TLS_KEY and settings.SYNC_TLS_CA):
                raise SyncUnavailable("set MASTER_SYNC_TLS_CERT, _KEY and _CA (mutual TLS)")
            verify = mtls_client_context(
                cert=settings.SYNC_TLS_CERT, key=settings.SYNC_TLS_KEY, ca_cert=settings.SYNC_TLS_CA
            )
        self.rt = runtime
        self.http = httpx.AsyncClient(
            base_url=settings.DISTRIBUTOR_URL or "",
            verify=verify,
            transport=transport,
            timeout=settings.SYNC_TIMEOUT_SECONDS,
            follow_redirects=False,
        )

    def _headers(self, method: str, path: str, body: bytes) -> dict[str, str]:
        header = sign_request(
            self.rt.keys, method=method, path=path, body=body, now=self.rt.clock.now()
        )
        return {HEADER_NAME: header}

    async def get(self, path: str) -> httpx.Response:
        return await self.http.get(path, headers=self._headers("GET", path, b""))

    async def post(self, path: str, body: bytes) -> httpx.Response:
        headers = {**self._headers("POST", path, body), "Content-Type": "application/octet-stream"}
        return await self.http.post(path, content=body, headers=headers)

    async def close(self) -> None:
        await self.http.aclose()


class SyncWorker:
    def __init__(self, runtime: Runtime, client: DistributorClient) -> None:
        self.rt = runtime
        self.client = client

    async def run_once(self) -> SyncReport:
        report = SyncReport()
        now = self.rt.clock.now()
        self.rt.sync.last_attempt_at = now
        async with self.rt.db.reader() as session:
            running = await WaveRepo(session).running()
        if running:
            self.rt.sync.paused_reason = "a wave is running"
            report.paused = True
            return report
        self.rt.sync.paused_reason = None
        try:
            await self._pull(report)
        except httpx.HTTPError as exc:
            report.errors.append(f"pull: {describe_failure(exc)}")
            logger.warning("sync.pull_failed: %s", describe_failure(exc))
        pulled = not report.errors
        await self._push(report)
        if pulled:  # the link works: also report the PCs (no second copy of a link error)
            await self._report_pcs(report)
            await self._pull_proctors(report)
        self.rt.sync.last_error = "; ".join(report.errors) or None
        if not report.errors:
            self.rt.sync.last_success_at = self.rt.clock.now()
        else:
            async with self.rt.db.writer() as session, session.begin():
                await EventRepo(session).record(
                    self.rt.clock.now(), EventKind.SYNC_FAILED, errors=report.errors
                )
        return report

    async def _pull(self, report: SyncReport) -> None:
        response = await self.client.get(PACKAGES_PATH)
        response.raise_for_status()
        listing = response.json().get("packages", [])
        async with self.rt.db.reader() as session:
            known = await PackageRepo(session).known_ids()
        importer = PackageImporter(self.rt)
        for item in listing:
            package_id = str(item.get("package_id", ""))
            if package_id in known or len(package_id) != 32:
                continue
            if int(item.get("size", 0)) > self.rt.settings.PACKAGE_MAX_BYTES:
                report.rejected.append(f"{package_id}: too large")
                continue
            path = f"{PACKAGES_PATH}/{package_id}"
            download = await self.client.get(path)
            download.raise_for_status()
            data = download.content
            if hashlib.sha256(data).hexdigest() != item.get("sha256"):
                report.rejected.append(f"{package_id}: hash differs from the listing")
                continue
            outcome = await importer.import_package(data)
            (report.imported if outcome.accepted else report.rejected).append(
                package_id if outcome.accepted else f"{package_id}: {outcome.reason}"
            )

    async def _push(self, report: SyncReport) -> None:
        now = self.rt.clock.now()
        cap = timedelta(seconds=self.rt.settings.SYNC_BACKOFF_MAX_SECONDS)
        async with self.rt.db.reader() as session:
            due = await OutboxRepo(session).due(now)
        for item in due:
            error = receipt = None
            try:
                response = await self.client.post(RESULTS_PATH, item.data)
                if response.status_code != httpx.codes.OK:
                    error = describe_failure(
                        httpx.HTTPStatusError("", request=response.request, response=response)
                    )
                else:
                    receipt = base64.b64decode(response.json()["receipt"], validate=True)
                    verify_receipt(receipt, item.data, distributor_key=self.rt.distributor_key)
            except (httpx.HTTPError, KeyError, ValueError, ReceiptRejected) as exc:
                error, receipt = describe_failure(exc), None
            await self._record_attempt(item.results_id, receipt, error, cap)
            if error:
                report.errors.append(f"results {item.results_id[:8]}: {error}")
            else:
                report.acknowledged.append(item.results_id)

    async def _pull_proctors(self, report: SyncReport) -> None:
        """Who may sign in on this lab's proctor screen (the coordinator's People page)."""
        try:
            response = await self.client.get(PROCTORS_PATH)
            response.raise_for_status()
            proctors = parse_proctor_list(response.json(), self.rt.settings.LAB_ID)
        except (httpx.HTTPError, ValueError) as exc:
            report.errors.append(f"proctors: {describe_failure(exc)}")
            return
        await ProctorService(self.rt).replace_from_distributor(proctors)

    async def _report_pcs(self, report: SyncReport) -> None:
        """Tell the distributor how many PCs this lab has (waves are planned on working PCs)."""
        counts = {s: 0 for s in PcStatus}
        for record in self.rt.lab.pcs.values():
            counts[record.status] += 1
        body = json.dumps(
            {
                "format_version": 1,
                "working": counts[PcStatus.ACTIVE],
                "out_of_service": counts[PcStatus.OUT_OF_SERVICE],
                "pending": counts[PcStatus.PENDING],
            }
        ).encode()
        try:
            response = await self.client.post(LAB_STATUS_PATH, body)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            report.errors.append(f"lab status: {describe_failure(exc)}")

    async def _record_attempt(
        self, results_id: str, receipt: bytes | None, error: str | None, cap: timedelta
    ) -> None:
        now = self.rt.clock.now()
        async with self.rt.db.writer() as session, session.begin():
            item = await OutboxRepo(session).get(results_id)
            if item is None or item.acknowledged_at is not None:
                return
            wave = await WaveRepo(session).get(item.package_id, item.wave)
            item.attempts += 1
            if receipt is not None:
                item.receipt = receipt
                item.acknowledged_at = now
                item.last_error = None
                if wave is not None:
                    wave.state = WaveState.ACKNOWLEDGED
                await EventRepo(session).record(
                    now,
                    EventKind.RESULTS_ACKNOWLEDGED,
                    item.package_id,
                    item.wave,
                    results_id=results_id,
                )
            else:
                item.last_error = error
                item.next_attempt_at = now + backoff(item.attempts, cap)
                if wave is not None and wave.state is WaveState.SEALED:
                    wave.state = WaveState.EXPORTED  # it has left the outbox at least once
                await EventRepo(session).record(
                    now,
                    EventKind.RESULTS_UPLOADED,
                    item.package_id,
                    item.wave,
                    results_id=results_id,
                    error=error,
                )

    async def run_forever(self, stop: asyncio.Event, wake: asyncio.Event | None = None) -> None:
        """Run until `stop`; `wake` (the proctor's "Sync now") cuts the wait short."""
        interval = self.rt.settings.SYNC_INTERVAL_SECONDS
        failures = 0
        wake = wake or asyncio.Event()
        while not stop.is_set():
            try:
                report = await self.run_once()
                failures = failures + 1 if report.errors else 0
            except Exception:  # the worker must outlive any single failure; logged, retried
                logger.exception("sync.unexpected_error")
                failures += 1
            delay = (
                interval
                if failures == 0
                else backoff(
                    failures, timedelta(seconds=self.rt.settings.SYNC_BACKOFF_MAX_SECONDS)
                ).total_seconds()
            )
            waiters = [asyncio.ensure_future(stop.wait()), asyncio.ensure_future(wake.wait())]
            await asyncio.wait(waiters, timeout=delay, return_when=asyncio.FIRST_COMPLETED)
            for waiter in waiters:
                waiter.cancel()
            wake.clear()
