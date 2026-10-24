"""Receiving sealed results from a master and answering with a signed receipt.

Retry-safe: the same file sent again returns the same stored receipt. A different file for a
wave already received is refused (a wave's results are accepted once), and so are results for
a package or wave this distributor never issued to that lab. Marks and the roster count check
are in controllers/marks.py.
"""

import hashlib
from datetime import UTC, datetime

from exam_core.keys import PrivateKeyBundle
from exam_core.results import ResultsRejected, open_results, read_results_header, sign_receipt
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from distributor.controllers.labs import enrollment_keys
from distributor.enums import AuditAction
from distributor.models import tables as t
from distributor.models.repositories import AuditRepo, LabRepo
from distributor.settings import Settings
from distributor.signals import Signal, SignalError


class ResultsController:
    def __init__(self, session: AsyncSession, settings: Settings, keys: PrivateKeyBundle) -> None:
        self.session = session
        self.settings = settings
        self.keys = keys

    async def receive(self, lab_id: str, data: bytes) -> bytes:
        try:
            header = read_results_header(data, self.settings.RESULTS_MAX_BYTES)
        except ResultsRejected as exc:
            raise SignalError(Signal.RESULTS_REJECTED, exc.reason.value) from exc
        if header.lab_id != lab_id:
            raise SignalError(Signal.RESULTS_REJECTED, "results are for another lab")
        digest = hashlib.sha256(data).hexdigest()

        async with self.session.begin():
            existing = await self.session.get(t.ResultsFile, header.results_id)
            if existing is not None:
                if existing.sha256 != digest:
                    raise SignalError(Signal.RESULTS_CONFLICT)
                return existing.receipt  # a retry: same answer, nothing stored twice
            enrollment = await LabRepo(self.session).active_enrollment(lab_id)
            if enrollment is None:
                raise SignalError(Signal.SYNC_UNAUTHORIZED)
            try:
                _, payload = open_results(
                    data,
                    lab_key=enrollment_keys(lab_id, enrollment),
                    distributor_keys=self.keys,
                    max_bytes=self.settings.RESULTS_MAX_BYTES,
                )
            except ResultsRejected as exc:
                raise SignalError(Signal.RESULTS_REJECTED, exc.reason.value) from exc
            await self._check_issued(lab_id, header.exam_id, header.package_id, header.wave)
            same_wave = await self.session.scalar(
                select(t.ResultsFile).where(
                    t.ResultsFile.exam_id == header.exam_id,
                    t.ResultsFile.lab_id == lab_id,
                    t.ResultsFile.wave == header.wave,
                )
            )
            if same_wave is not None:
                raise SignalError(Signal.RESULTS_CONFLICT)
            received_at = datetime.now(UTC)
            receipt = sign_receipt(
                data, header, distributor_keys=self.keys, received_at=received_at
            )
            self.session.add(
                t.ResultsFile(
                    results_id=header.results_id,
                    lab_id=lab_id,
                    exam_id=header.exam_id,
                    package_id=header.package_id,
                    wave=header.wave,
                    data=data,
                    sha256=digest,
                    payload=payload.model_dump(mode="json"),
                    receipt=receipt,
                    received_at=received_at,
                )
            )
            try:
                await self.session.flush()
            except IntegrityError as exc:
                raise SignalError(Signal.RESULTS_CONFLICT) from exc
            await AuditRepo(self.session).record(
                f"lab:{lab_id}",
                AuditAction.RESULTS_RECEIVED,
                results_id=header.results_id,
                exam_id=header.exam_id,
                wave=header.wave,
                **payload.counts.model_dump(),
            )
        return receipt

    async def _check_issued(self, lab_id: str, exam_id: str, package_id: str, wave: int) -> None:
        """Signed by the lab is not enough: the package and wave must be ones we sent it."""
        package = await self.session.get(t.Package, package_id)
        if package is None or (package.exam_id, package.lab_id) != (exam_id, lab_id):
            raise SignalError(Signal.RESULTS_REJECTED, "not a package issued to this lab")
        if await self.session.get(t.ExamWave, (exam_id, lab_id, wave)) is None:
            raise SignalError(Signal.RESULTS_REJECTED, "not a wave of this exam in this lab")
