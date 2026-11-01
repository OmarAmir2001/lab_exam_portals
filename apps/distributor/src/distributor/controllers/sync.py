"""The master-facing side: authenticate signed requests, list and serve published packages."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from exam_core.sync_auth import SyncAuthError, parse_and_verify, peek_lab_id
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from distributor.controllers.labs import enrollment_keys
from distributor.enums import AuditAction
from distributor.models import tables as t
from distributor.models.repositories import (
    AuditRepo,
    LabRepo,
    NonceRepo,
    PackageRepo,
    ProctorRepo,
    end_read,
)
from distributor.settings import Settings
from distributor.signals import Signal, SignalError

NONCE_RETENTION = timedelta(days=1)
RATE_WINDOW = timedelta(minutes=1)


@dataclass(frozen=True)
class PackageInfo:
    package_id: str
    exam_id: str
    sha256: str
    size: int
    valid_until: datetime


class LabStatus(BaseModel):
    """What a lab master reports about its PCs on each sync (its Lab PCs page)."""

    model_config = ConfigDict(extra="forbid")
    format_version: Literal[1]
    working: int = Field(ge=0, le=1000)
    out_of_service: int = Field(ge=0, le=1000)
    pending: int = Field(ge=0, le=1000)


class SyncController:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings

    async def authenticate(
        self, header: str, *, method: str, path: str, body: bytes, now: datetime
    ) -> str:
        """Return the verified lab ID, or raise SignalError. Each nonce works once."""
        claimed = peek_lab_id(header)
        if claimed is None:
            raise SignalError(Signal.SYNC_UNAUTHORIZED)
        async with self.session.begin():
            enrollment = await LabRepo(self.session).active_enrollment(claimed)
            if enrollment is None:
                raise SignalError(Signal.SYNC_UNAUTHORIZED)
            key = enrollment_keys(claimed, enrollment)
            try:
                claim = parse_and_verify(
                    header,
                    method=method,
                    path=path,
                    body=body,
                    now=now,
                    max_skew=timedelta(seconds=self.settings.SYNC_MAX_CLOCK_SKEW_SECONDS),
                    lookup_key=lambda lab: key if lab == claimed else None,
                )
            except SyncAuthError as exc:
                raise SignalError(Signal.SYNC_UNAUTHORIZED, exc.failure.value) from exc
            nonces = NonceRepo(self.session)
            if await nonces.count_since(claim.lab_id, now - RATE_WINDOW) >= (
                self.settings.SYNC_RATE_LIMIT_PER_MINUTE
            ):
                raise SignalError(Signal.SYNC_RATE_LIMITED)
            if not await nonces.claim(claim.lab_id, claim.nonce):
                raise SignalError(Signal.SYNC_REPLAYED)
            await nonces.prune(now - NONCE_RETENTION)
            await LabRepo(self.session).touch_contact(claim.lab_id, now)
        return claim.lab_id

    async def list_packages(self, lab_id: str, now: datetime) -> list[PackageInfo]:
        rows = await PackageRepo(self.session).published_for_lab(lab_id, now)
        await end_read(self.session)
        return [PackageInfo(p.id, p.exam_id, p.sha256, p.size, p.valid_until) for p in rows]

    async def download(self, lab_id: str, package_id: str) -> bytes:
        async with self.session.begin():
            package = await PackageRepo(self.session).published_by_id(package_id, lab_id)
            if package is None:
                raise SignalError(Signal.NOT_FOUND)  # someone else's or unknown: same answer
            await AuditRepo(self.session).record(
                f"lab:{lab_id}", AuditAction.PACKAGE_DOWNLOADED, package_id=package_id
            )
            return package.data

    async def proctors(self, lab_id: str) -> list[t.User]:
        """The proctors who may sign in at this lab (active, assigned). The master replaces its
        list with this one, so removing access or a lab reaches it on the next sync."""
        rows = await ProctorRepo(self.session).for_lab(lab_id)
        await end_read(self.session)
        return rows

    async def record_lab_status(self, lab_id: str, body: bytes, now: datetime) -> None:
        try:
            status = LabStatus.model_validate_json(body)
        except ValidationError as exc:
            raise SignalError(Signal.RESULTS_REJECTED, "malformed lab status") from exc
        async with self.session.begin():
            lab = await LabRepo(self.session).get(lab_id)
            if lab is None:
                raise SignalError(Signal.NOT_FOUND)
            lab.working_pcs = status.working
            lab.out_of_service_pcs = status.out_of_service
            lab.pending_pcs = status.pending
            lab.pcs_reported_at = now
