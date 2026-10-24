"""Labs and their enrollment (public keys checked in person)."""

from datetime import UTC, datetime
from enum import StrEnum

from exam_core.ids import validate_lab_id
from exam_core.keys import KeyRole, PublicKeyBundle, fingerprints_match
from sqlalchemy.ext.asyncio import AsyncSession

from distributor.enums import AuditAction
from distributor.models import tables as t
from distributor.models.repositories import AuditRepo, LabRepo, end_read


class LabError(ValueError):
    pass


class RemoveOutcome(StrEnum):
    DELETED = "deleted"
    KEPT_FOR_HISTORY = "kept_for_history"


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
            existing = await LabRepo(self.session).get(lab_id)
            if existing is not None and existing.removed_at is not None:
                raise LabError(f"lab {lab_id} was removed; restore it under Removed labs")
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
            if await labs.usable(bundle.owner_id) is None:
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

    async def remove(self, lab_id: str, actor: str) -> RemoveOutcome:
        """Remove a lab. Never used: deleted. Used by past exams: kept for their history and
        results, but offered for no new exam and its master is revoked. Refused while an exam
        still in use (not archived or cancelled) includes it."""
        async with self.session.begin():
            labs = LabRepo(self.session)
            lab = await labs.usable(lab_id)
            if lab is None:
                raise LabError(f"no lab {lab_id!r}")
            in_use = await labs.active_exams(lab_id)
            if in_use:
                raise LabError(
                    f"{lab_id} is in {', '.join(in_use)}: take it off those exams (before "
                    "publishing) or archive them first"
                )
            now = datetime.now(UTC)
            if await labs.has_history(lab_id):
                lab.removed_at = now
                await labs.revoke(lab_id, now)
                outcome = RemoveOutcome.KEPT_FOR_HISTORY
            else:
                await labs.delete(lab)
                outcome = RemoveOutcome.DELETED
            await AuditRepo(self.session).record(
                actor, AuditAction.LAB_REMOVED, lab_id=lab_id, outcome=outcome.value
            )
        return outcome

    async def restore(self, lab_id: str, actor: str) -> None:
        """Bring a removed lab back. Its master must be enrolled again."""
        async with self.session.begin():
            lab = await LabRepo(self.session).get(lab_id)
            if lab is None or lab.removed_at is None:
                return  # nothing to restore: safe to repeat
            lab.removed_at = None
            await AuditRepo(self.session).record(actor, AuditAction.LAB_RESTORED, lab_id=lab_id)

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
