"""Labs and their enrollment (public keys checked in person)."""

from datetime import UTC, datetime

from exam_core.ids import validate_lab_id
from exam_core.keys import KeyRole, PublicKeyBundle, fingerprints_match
from sqlalchemy.ext.asyncio import AsyncSession

from distributor.enums import AuditAction
from distributor.models import tables as t
from distributor.models.repositories import AuditRepo, LabRepo, end_read


class LabError(ValueError):
    pass


NAME_MAX = 200


class LabController:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def save_lab(
        self, lab_id: str, name: str, seat_count: int, actor: str, location: str = ""
    ) -> None:
        validate_lab_id(lab_id)
        if seat_count < 1:
            raise LabError("a lab needs at least one seat")
        location = location.strip()
        if len(location) > NAME_MAX:
            raise LabError("the location is too long")
        async with self.session.begin():
            await LabRepo(self.session).upsert(lab_id, name.strip() or lab_id, seat_count, location)
            await AuditRepo(self.session).record(
                actor, AuditAction.LAB_SAVED, lab_id=lab_id, seats=seat_count, location=location
            )

    async def enroll(
        self,
        bundle: PublicKeyBundle,
        signing_fingerprint: str,
        encryption_fingerprint: str,
        actor: str,
    ) -> bool:
        """Register a master's public keys. Returns False if these exact keys were already enrolled.

        Different keys for a lab with an active enrollment are refused: revoke it first.
        """
        if bundle.role is not KeyRole.LAB_MASTER:
            raise LabError("only lab_master public keys can be enrolled")
        if not fingerprints_match(bundle, signing_fingerprint, encryption_fingerprint):
            raise LabError("fingerprints do not match; do not enroll this lab")
        async with self.session.begin():
            labs = LabRepo(self.session)
            if await labs.get(bundle.owner_id) is None:
                raise LabError(f"lab {bundle.owner_id!r} does not exist; add it first")
            active = await labs.active_enrollment(bundle.owner_id)
            if active is not None:
                if (active.signing_public, active.encryption_public) == (
                    bundle.signing_public,
                    bundle.encryption_public,
                ):
                    return False
                raise LabError("this lab is enrolled with different keys; revoke it first")
            await labs.enroll(bundle.owner_id, bundle.signing_public, bundle.encryption_public)
            await AuditRepo(self.session).record(
                actor,
                AuditAction.LAB_ENROLLED,
                lab_id=bundle.owner_id,
                signing_fingerprint=bundle.signing_fingerprint,
            )
        return True

    async def revoke(self, lab_id: str, actor: str) -> int:
        async with self.session.begin():
            count = await LabRepo(self.session).revoke(lab_id, datetime.now(UTC))
            if count:
                await AuditRepo(self.session).record(actor, AuditAction.LAB_REVOKED, lab_id=lab_id)
        return count

    async def list(self) -> list[tuple[t.Lab, t.LabEnrollment | None]]:
        rows = await LabRepo(self.session).list_all()
        await end_read(self.session)
        return rows


def enrollment_keys(lab_id: str, enrollment: t.LabEnrollment) -> PublicKeyBundle:
    return PublicKeyBundle(
        role=KeyRole.LAB_MASTER,
        owner_id=lab_id,
        signing_public=enrollment.signing_public,
        encryption_public=enrollment.encryption_public,
    )
