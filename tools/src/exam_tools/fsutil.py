"""File helpers: secrets are created once with mode 0600; state files are replaced atomically."""

import os
import stat
import tempfile
from pathlib import Path

PRIVATE_FILE_MODE = 0o600
PRIVATE_DIR_MODE = 0o700


class ToolError(Exception):
    """An expected operator error: shown to the user without a traceback."""


def ensure_private_dir(path: Path) -> None:
    path.mkdir(mode=PRIVATE_DIR_MODE, parents=True, exist_ok=True)


def write_private_new(path: Path, data: bytes) -> None:
    """Create a secret file with mode 0600. Refuse to overwrite an existing one."""
    ensure_private_dir(path.parent)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, PRIVATE_FILE_MODE)
    except FileExistsError as exc:
        raise ToolError(f"{path} already exists; refusing to overwrite a private key") from exc
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def read_private(path: Path) -> bytes:
    """Read a secret file, refusing it if group or others can read it."""
    if not path.is_file():
        raise ToolError(f"{path} not found")
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ToolError(f"{path} is readable by other users; run: chmod 600 {path}")
    return path.read_bytes()


def write_atomic(path: Path, data: bytes, mode: int = 0o644) -> None:
    """Write to a temp file in the same directory, then rename over the target."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_new(path: Path, data: bytes, mode: int = 0o644) -> None:
    """Write a non-secret file that must not already exist."""
    if path.exists():
        raise ToolError(f"{path} already exists; refusing to overwrite")
    write_atomic(path, data, mode)
