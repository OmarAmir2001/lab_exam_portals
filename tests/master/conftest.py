"""Lab master test fixtures: a temp SQLite file, real keys, real sealed packages, a fake clock."""

import asyncio
import hashlib
import io
import os
import secrets
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from exam_core.enums import ImageMediaType, QuestionType
from exam_core.keys import KeyRole, PrivateKeyBundle, generate_key_bundle
from exam_core.package import (
    ImageData,
    PackageMeta,
    PackagePool,
    PackageWaveMeta,
    RosterEntry,
    seal_package,
)
from exam_core.recipe import PoolEntry, Recipe, RecipeRule
from exam_core.student_auth import PasswordKind, hash_exam_password
from exam_core.timer import MasterClock
from exam_core.wavecode import KdfParams, generate_wave_code
from httpx import ASGITransport, AsyncClient
from master.db import open_database
from master.lab_config import LabConfig, LabPcs
from master.runtime import Runtime
from master.settings import Settings
from PIL import Image as PILImage

from tests.exam_core.factories import mcq, true_false

ROOT = Path(__file__).resolve().parents[2]
T0 = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
LAB_ID = "lab-2305"
SEAT_ADDRESSES = {1: "10.0.0.11", 2: "10.0.0.12", 3: "10.0.0.13"}
PROCTOR = "10.0.0.99"
DURATION = 900
DISTRIBUTOR = generate_key_bundle(KeyRole.DISTRIBUTOR, "distributor")
LAB = generate_key_bundle(KeyRole.LAB_MASTER, LAB_ID)
OTHER_LAB = generate_key_bundle(KeyRole.LAB_MASTER, "lab-2306")


class FakeClock:
    """Wall and monotonic clocks the test controls."""

    def __init__(self, wall: datetime) -> None:
        self.wall_value = wall
        self.mono_value = 5000.0

    def wall(self) -> datetime:
        return self.wall_value

    def mono(self) -> float:
        return self.mono_value

    def advance(self, seconds: float) -> None:
        self.wall_value += timedelta(seconds=seconds)
        self.mono_value += seconds


def tiny_png() -> bytes:
    """A 2x2 picture made at test time (no binary fixtures in the repo)."""
    out = io.BytesIO()
    PILImage.new("RGB", (2, 2), (20, 80, 160)).save(out, format="PNG")
    return out.getvalue()


PICTURE = tiny_png()
PICTURE_SHA = hashlib.sha256(PICTURE).hexdigest()


def _pool() -> PackagePool:
    """Every MCQ shows the same picture, so every paper carries one."""
    entries = []
    for n in range(4):
        q = mcq(options=("a", "b", "c"), correct=(0,))
        question = q.question.model_copy(update={"id": f"m{n}", "image": PICTURE_SHA})
        entries.append(PoolEntry(rule_index=0, question=question))
    for n in range(3):
        q = true_false()
        entries.append(
            PoolEntry(rule_index=1, question=q.question.model_copy(update={"id": f"t{n}"}))
        )
    return PackagePool(
        entries=tuple(entries),
        images={PICTURE_SHA: ImageData(media_type=ImageMediaType.PNG, data=PICTURE)},
    )


RECIPE = Recipe(
    rules=(
        RecipeRule(type=QuestionType.MCQ, count=1),
        RecipeRule(type=QuestionType.TRUE_FALSE, count=1),
    )
)
# Exam passwords (made up here): s1 generated, s2 provided by the roster source, s3 none (the
# proctor checks them in), s4 generated, in wave 2.
PASSWORDS = {"s1": "ABCD-EFGH", "s2": "Sun-Flower 7", "s4": "WXYZ-2345"}
_HASHES = {
    "s1": hash_exam_password(PASSWORDS["s1"], PasswordKind.GENERATED),
    "s2": hash_exam_password(PASSWORDS["s2"], PasswordKind.PROVIDED),
    "s4": hash_exam_password(PASSWORDS["s4"], PasswordKind.GENERATED),
}
ROSTER = (
    RosterEntry(student_id="s1", name="طالب أول", wave=1, password_hash=_HASHES["s1"]),
    RosterEntry(student_id="s2", name="Student Two", wave=1, password_hash=_HASHES["s2"]),
    RosterEntry(student_id="s3", name="Student Three", wave=1),
    RosterEntry(student_id="s4", name="Student Four", wave=2, password_hash=_HASHES["s4"]),
)


@dataclass
class SealedExam:
    data: bytes
    codes: dict[int, str]
    exam_id: str = "cs101-mid"


def make_package(
    *,
    exam_id: str = "cs101-mid",
    lab_keys: PrivateKeyBundle = LAB,
    signer: PrivateKeyBundle = DISTRIBUTOR,
    valid_from: datetime = T0 - timedelta(hours=1),
    valid_until: datetime = T0 + timedelta(days=1),
) -> SealedExam:
    codes = {1: generate_wave_code(), 2: generate_wave_code()}
    meta = PackageMeta(
        exam_id=exam_id,
        exam_title="CS101 Midterm",
        subject="CS101",
        lab_id=lab_keys.owner_id,
        duration_seconds=DURATION,
        recipe=RECIPE,
        waves=(PackageWaveMeta(number=1), PackageWaveMeta(number=2)),
        roster=ROSTER,
    )
    data = seal_package(
        meta=meta,
        pool=_pool(),
        lab_keys=lab_keys.public(),
        distributor_keys=signer,
        wave_codes=codes,
        valid_from=valid_from,
        valid_until=valid_until,
        kdf=KdfParams.interactive(),
        created_at=T0 - timedelta(days=2),
    )
    return SealedExam(data, codes, exam_id)


@dataclass
class Env:
    settings: Settings
    clock: FakeClock
    runtime: Runtime
    data_dir: Path
    restarts: list[Runtime] = field(default_factory=list)


def _write_files(tmp: Path) -> dict[str, Path]:
    keys = tmp / "keys"
    keys.mkdir(parents=True)
    private = keys / "private.json"
    private.write_bytes(LAB.model_dump_json().encode())
    private.chmod(0o600)
    dist = keys / "distributor.json"
    dist.write_bytes(DISTRIBUTOR.public().model_dump_json().encode())
    lab_yaml = tmp / "lab.yaml"
    lab_yaml.write_text(
        f"lab_id: {LAB_ID}\nseats:\n" + "".join(f"  {s}: {a}\n" for s, a in SEAT_ADDRESSES.items())
    )
    return {"keys": private, "dist": dist, "lab": lab_yaml}


def make_settings(tmp: Path, **overrides: object) -> Settings:
    files = (
        _write_files(tmp)
        if not (tmp / "keys").exists()
        else {
            "keys": tmp / "keys/private.json",
            "dist": tmp / "keys/distributor.json",
            "lab": tmp / "lab.yaml",
        }
    )
    values: dict = {
        "DATA_DIR": tmp / "data",
        "LAB_ID": LAB_ID,
        "LAB_CONFIG_PATH": files["lab"],
        "KEYS_PATH": files["keys"],
        "DISTRIBUTOR_PUBLIC_KEY_PATH": files["dist"],
        "ADMIN_ALLOWED_ADDRESSES": [PROCTOR],
        "GRACE_SECONDS": 5,
        "LATE_START_MINUTES": 10,
        "_env_file": None,
    }
    values.update(overrides)
    return Settings(**values)


def migrate(settings: Settings) -> None:
    settings.DATA_DIR.mkdir(parents=True, exist_ok=True)
    config = Config(str(ROOT / "apps/master/alembic.ini"))
    config.attributes["database_url"] = f"sqlite+aiosqlite:///{settings.sqlite_path}"
    command.upgrade(config, "head")


def runtime_for(settings: Settings, clock: FakeClock, floor: datetime | None = None) -> Runtime:
    import yaml

    config = LabConfig.model_validate(yaml.safe_load(settings.LAB_CONFIG_PATH.read_text()))
    lab = LabPcs.from_seats(config.lab_id, dict(config.seats), settings.PC_NETWORKS)
    return Runtime(
        settings=settings,
        db=open_database(settings.sqlite_path),
        lab=lab,
        clock=MasterClock(wall=clock.wall, mono=clock.mono, floor=floor),
        keys=LAB,
        distributor_key=DISTRIBUTOR.public(),
    )


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    settings = make_settings(tmp_path)
    await asyncio.to_thread(migrate, settings)  # Alembic's async env runs its own event loop
    clock = FakeClock(T0)
    runtime = runtime_for(settings, clock)
    environment = Env(settings, clock, runtime, settings.DATA_DIR)
    yield environment
    await runtime.db.close()
    for extra in environment.restarts:
        await extra.db.close()


def client_for(app, address: str) -> AsyncClient:
    # https: the session cookies are Secure, as on a lab network with TLS
    return AsyncClient(
        transport=ASGITransport(app=app, client=(address, 40000)), base_url="https://master"
    )


_PCS: dict[str, tuple[int, AsyncClient]] = {}


@pytest.fixture(autouse=True)
def _fresh_browsers() -> Iterator[None]:
    _PCS.clear()  # no cookie carries over from one test to the next
    yield
    _PCS.clear()


def pc_client(runtime: Runtime, address: str) -> AsyncClient:
    """The browser on one lab PC: its cookies last the whole test, also across a master restart
    (a new runtime), as a kiosk browser's would."""
    from master.web.portal_app import create_portal_app

    known = _PCS.get(address)
    if known is None or known[0] != id(runtime):
        client = client_for(create_portal_app(runtime), address)
        if known is not None:
            client.cookies = known[1].cookies
        _PCS[address] = (id(runtime), client)
    return _PCS[address][1]


PROCTOR_USER = "proctor.test"
PROCTOR_PASSWORD = secrets.token_urlsafe(16)  # made up per test run


async def proctor_client(runtime: Runtime, address: str = PROCTOR) -> AsyncClient:
    """A signed-in proctor at the proctor station (a local account made for the test)."""
    from master.controllers.proctors import ProctorService
    from master.web.admin_app import create_admin_app

    await ProctorService(runtime).add_local(PROCTOR_USER, "Test Proctor", PROCTOR_PASSWORD)
    client = AsyncClient(
        transport=ASGITransport(app=create_admin_app(runtime), client=(address, 40000)),
        base_url="https://master",  # the session cookie is Secure, as in production
    )
    response = await client.post(
        "/login", data={"username": PROCTOR_USER, "password": PROCTOR_PASSWORD}
    )
    assert response.status_code == 303, response.text
    return client


SeatClient = Callable[[int], AsyncClient]
os.environ.setdefault("MASTER_DATA_DIR", "/nonexistent")  # never read real settings in tests
