"""Lab enrollment at the distributor: register a lab master's public keys once.

The admin reads the fingerprints off the master's screen in person and types them in;
a bundle is enrolled only if both match. Until the distributor database exists
(Phase 2), the registry is a JSON file replaced atomically.
"""

from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from exam_core.keys import KeyRole, PublicKeyBundle
from pydantic import BaseModel, Field

from exam_tools.fsutil import ToolError, write_atomic

REGISTRY_FORMAT_VERSION = 1


class EnrolledLab(BaseModel):
    lab_id: str
    keys: PublicKeyBundle
    enrolled_at: datetime
    revoked_at: datetime | None = None

    @property
    def is_active(self) -> bool:
        return self.revoked_at is None


class EnrollmentRegistry(BaseModel):
    format_version: Literal[1] = REGISTRY_FORMAT_VERSION
    labs: list[EnrolledLab] = Field(default_factory=list)

    def active(self, lab_id: str) -> EnrolledLab | None:
        return next((e for e in self.labs if e.lab_id == lab_id and e.is_active), None)


def _normalize_fingerprint(value: str) -> str:
    return "".join(ch for ch in value.upper() if ch.isalnum())


def load_registry(path: Path) -> EnrollmentRegistry:
    if not path.exists():
        return EnrollmentRegistry()
    return EnrollmentRegistry.model_validate_json(path.read_bytes())


def save_registry(path: Path, registry: EnrollmentRegistry) -> None:
    write_atomic(path, registry.model_dump_json(indent=2).encode())


def enroll_lab(
    registry_path: Path,
    bundle: PublicKeyBundle,
    signing_fingerprint: str,
    encryption_fingerprint: str,
) -> EnrolledLab:
    """Enroll a lab's public keys after an in-person fingerprint check.

    Safe to repeat: enrolling the same keys again returns the existing entry. Enrolling
    different keys for an active lab is refused; revoke the old enrollment first.
    """
    if bundle.role is not KeyRole.LAB_MASTER:
        raise ToolError("only lab_master public keys can be enrolled")
    if _normalize_fingerprint(signing_fingerprint) != _normalize_fingerprint(
        bundle.signing_fingerprint
    ):
        raise ToolError("signing key fingerprint does not match; do not enroll this lab")
    if _normalize_fingerprint(encryption_fingerprint) != _normalize_fingerprint(
        bundle.encryption_fingerprint
    ):
        raise ToolError("encryption key fingerprint does not match; do not enroll this lab")

    registry = load_registry(registry_path)
    current = registry.active(bundle.owner_id)
    if current is not None:
        if current.keys == bundle:
            return current
        raise ToolError(
            f"lab {bundle.owner_id!r} is already enrolled with different keys; "
            "revoke the old enrollment first"
        )

    entry = EnrolledLab(lab_id=bundle.owner_id, keys=bundle, enrolled_at=datetime.now(UTC))
    registry.labs.append(entry)
    save_registry(registry_path, registry)
    return entry


def revoke_lab(registry_path: Path, lab_id: str) -> EnrolledLab:
    """Revoke a lab's active enrollment (lost or replaced master). Idempotent."""
    registry = load_registry(registry_path)
    current = registry.active(lab_id)
    if current is None:
        revoked = [e for e in registry.labs if e.lab_id == lab_id]
        if revoked:
            return revoked[-1]
        raise ToolError(f"lab {lab_id!r} is not enrolled")
    current.revoked_at = datetime.now(UTC)
    save_registry(registry_path, registry)
    return current
