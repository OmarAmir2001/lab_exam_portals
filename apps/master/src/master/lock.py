"""One master process per data folder, and no restore while it runs.

`lab-master` holds an exclusive lock on DATA_DIR/master.lock for as long as it runs; a second
master on the same folder, or `lab-master-admin backup restore`, can't take it and says so. The
operating system drops the lock when the process ends, even after a crash.
"""

import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

LOCK_FILE = "master.lock"


class LockHeld(RuntimeError):
    """Another process (normally the running master) holds the lock."""


@contextmanager
def exclusive(data_dir: Path) -> Iterator[None]:
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(data_dir / LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise LockHeld(f"the lab master is running on {data_dir} (stop it first)") from exc
        yield
    finally:
        os.close(fd)  # closing releases the lock
