"""Generate a party's long-term signing + encryption keys (`private.json`, `public.json`)."""

from pathlib import Path

from exam_core.keys import (
    DISTRIBUTOR_OWNER_ID,
    KeyRole,
    PrivateKeyBundle,
    PublicKeyBundle,
    generate_key_bundle,
)

from exam_tools.fsutil import ToolError, read_private, write_new, write_private_new

PRIVATE_KEYS_FILE = "private.json"
PUBLIC_KEYS_FILE = "public.json"


def generate_keys(role: KeyRole, lab_id: str | None, out_dir: Path) -> PublicKeyBundle:
    """Write a new key pair into `out_dir`. Refuses to overwrite existing keys."""
    if role is KeyRole.DISTRIBUTOR:
        if lab_id is not None:
            raise ToolError("--lab-id is only for lab_master keys")
        owner_id = DISTRIBUTOR_OWNER_ID
    else:
        if lab_id is None:
            raise ToolError("lab_master keys need --lab-id")
        owner_id = lab_id

    private_path = out_dir / PRIVATE_KEYS_FILE
    public_path = out_dir / PUBLIC_KEYS_FILE
    if private_path.exists() or public_path.exists():
        raise ToolError(f"keys already exist in {out_dir}; refusing to overwrite")

    bundle = generate_key_bundle(role, owner_id)
    public = bundle.public()
    write_private_new(private_path, bundle.model_dump_json(indent=2).encode())
    write_new(public_path, public.model_dump_json(indent=2).encode())
    return public


def load_private_keys(path: Path) -> PrivateKeyBundle:
    return PrivateKeyBundle.model_validate_json(read_private(path))


def load_public_keys(path: Path) -> PublicKeyBundle:
    if not path.is_file():
        raise ToolError(f"{path} not found")
    return PublicKeyBundle.model_validate_json(path.read_bytes())
