"""Process-wide state shared by the portal and admin listeners (one process, by design).

Holds things that must not live in the database: the master clock, this master's keys, the
pinned distributor key, and each open wave's decrypted question pool (memory only: after a
restart the proctor re-enters the wave code to admit new students; students already writing
keep going from the papers stored in the database).
"""

import asyncio
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from exam_core.keys import KeyRole, PrivateKeyBundle, PublicKeyBundle
from exam_core.package import PackagePool
from exam_core.timer import MasterClock

from master.db import Database
from master.lab_config import LabPcs
from master.settings import Settings


class StartupError(RuntimeError):
    pass


def load_master_keys(path: Path, lab_id: str) -> PrivateKeyBundle:
    if not path.is_file():
        raise StartupError(f"{path} not found")
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise StartupError(f"{path} is readable by other users; run: chmod 600 {path}")
    keys = PrivateKeyBundle.model_validate_json(path.read_bytes())
    if keys.role is not KeyRole.LAB_MASTER or keys.owner_id != lab_id:
        raise StartupError(f"{path} does not hold this lab's master keys")
    return keys


def load_distributor_key(path: Path) -> PublicKeyBundle:
    if not path.is_file():
        raise StartupError(f"{path} not found")
    key = PublicKeyBundle.model_validate_json(path.read_bytes())
    if key.role is not KeyRole.DISTRIBUTOR:
        raise StartupError(f"{path} is not the distributor's public key")
    return key


@dataclass
class SyncStatus:
    last_attempt_at: Any = None
    last_success_at: Any = None
    last_error: str | None = None
    paused_reason: str | None = None


@dataclass
class Runtime:
    settings: Settings
    db: Database
    lab: LabPcs
    clock: MasterClock
    keys: PrivateKeyBundle
    distributor_key: PublicKeyBundle
    pools: dict[tuple[str, int], PackagePool] = field(default_factory=dict)
    sync: SyncStatus = field(default_factory=SyncStatus)
    password_checks: asyncio.Semaphore = field(init=False)

    def __post_init__(self) -> None:
        self.password_checks = asyncio.Semaphore(self.settings.SIGN_IN_PARALLEL_CHECKS)
