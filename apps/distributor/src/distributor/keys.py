"""Loading the distributor's private signing/encryption keys from disk."""

import stat
from pathlib import Path

from exam_core.keys import KeyRole, PrivateKeyBundle


class KeyFileError(RuntimeError):
    pass


def load_distributor_keys(path: Path | None) -> PrivateKeyBundle:
    if path is None:
        raise KeyFileError(
            "set DISTRIBUTOR_DISTRIBUTOR_KEYS_PATH to the distributor's private.json"
        )
    if not path.is_file():
        raise KeyFileError(f"{path} not found")
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise KeyFileError(f"{path} is readable by other users; run: chmod 600 {path}")
    keys = PrivateKeyBundle.model_validate_json(path.read_bytes())
    if keys.role is not KeyRole.DISTRIBUTOR:
        raise KeyFileError(f"{path} does not hold distributor keys")
    return keys
