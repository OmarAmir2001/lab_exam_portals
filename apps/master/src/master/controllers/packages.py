"""Importing sealed packages. Anything not a valid, fresh package for this lab is rejected."""

import asyncio
import hashlib
from dataclasses import dataclass

from exam_core.package import (
    PackageMeta,
    PackageRejected,
    PackageRejection,
    open_meta,
    verify_package,
)

from master.enums import EventKind, PackageState, WaveState
from master.models import tables as t
from master.models.repositories import EventRepo, PackageRepo, RosterRepo, WaveRepo
from master.runtime import Runtime

ALREADY_USED = "already_used"
WAVE_ALREADY_RAN = "wave_already_ran"


@dataclass(frozen=True)
class ImportOutcome:
    accepted: bool
    package_id: str | None
    reason: str | None = None


class PackageImporter:
    def __init__(self, runtime: Runtime) -> None:
        self.rt = runtime

    async def import_package(self, data: bytes) -> ImportOutcome:
        now = self.rt.clock.now()
        digest = hashlib.sha256(data).hexdigest()
        settings = self.rt.settings
        try:
            header = await asyncio.to_thread(
                verify_package,
                data,
                distributor_key=self.rt.distributor_key,
                lab_id=self.rt.lab.lab_id,
                now=now,
                max_bytes=settings.PACKAGE_MAX_BYTES,
                min_kdf=settings.min_kdf,
            )
            meta: PackageMeta = await asyncio.to_thread(open_meta, header, self.rt.keys)
        except PackageRejected as exc:
            return await self._reject(digest, exc.reason.value)

        async with self.rt.db.writer() as session, session.begin():
            packages = PackageRepo(session)
            if await packages.get(header.package_id) is not None:
                reason = ALREADY_USED  # replay: a package is imported at most once
            else:
                reason = None
                current = await packages.ready_for_exam(header.exam_id)
                if current is not None:
                    if await WaveRepo(session).any_started_for_package(current.package_id):
                        reason = WAVE_ALREADY_RAN  # never swap questions under a running exam
                    else:
                        await packages.supersede(current.package_id)
                        await EventRepo(session).record(
                            now,
                            EventKind.PACKAGE_SUPERSEDED,
                            current.package_id,
                            by=header.package_id,
                        )
            if reason is None:
                await packages.add(
                    t.Package(
                        package_id=header.package_id,
                        exam_id=header.exam_id,
                        state=PackageState.READY,
                        data=data,
                        sha256=digest,
                        meta=meta.model_dump(mode="json"),
                        valid_from=header.valid_from,
                        valid_until=header.valid_until,
                        received_at=now,
                    )
                )
                for wave in meta.waves:
                    session.add(
                        t.Wave(
                            package_id=header.package_id,
                            number=wave.number,
                            state=WaveState.SCHEDULED,
                            cutoff=wave.cutoff,
                        )
                    )
                await session.flush()
                await RosterRepo(session).add_many(
                    [
                        t.RosterEntry(
                            package_id=header.package_id,
                            student_id=r.student_id,
                            name=r.name,
                            wave=r.wave,
                            added_at_desk=False,
                            password_hash=r.password_hash,
                        )
                        for r in meta.roster
                    ]
                )
                await EventRepo(session).record(
                    now,
                    EventKind.PACKAGE_IMPORTED,
                    header.package_id,
                    exam_id=header.exam_id,
                    students=len(meta.roster),
                    waves=len(meta.waves),
                )
        if reason is not None:
            return await self._reject(digest, reason)
        return ImportOutcome(True, header.package_id)

    async def _reject(self, digest: str, reason: str) -> ImportOutcome:
        now = self.rt.clock.now()
        async with self.rt.db.writer() as session, session.begin():
            await PackageRepo(session).reject(now, digest, reason)
            await EventRepo(session).record(now, EventKind.PACKAGE_REJECTED, reason=reason)
        return ImportOutcome(False, None, reason)


__all__ = [
    "ALREADY_USED",
    "WAVE_ALREADY_RAN",
    "ImportOutcome",
    "PackageImporter",
    "PackageRejection",
]
