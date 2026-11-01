"""Load test: many fake labs, each a real lab-master process, with simulated students taking one
exam at the same time over HTTP, each from its own PC address.

    uv run python scripts/load_test.py                     # 7 labs x 50 students, 1 s per answer
    uv run python scripts/load_test.py --think 0           # as fast as the masters allow
    uv run python scripts/load_test.py --labs 2 --seats 10 # a quick one

Each student signs in with their ID and exam password, starts, answers every question (with
`--think` seconds between answers, randomised), changes one answer, replays an old write (must
be ignored) and submits. The proctor then closes and seals every wave. Afterwards every answer a
student was told was saved is compared with each master's database.

Everything is generated in var/loadtest/ (keys, rosters, passwords) and nothing real is used.
With --metrics, the masters expose Prometheus metrics and docker/monitoring/prometheus/masters/
gets their targets, so the "lab masters" dashboard shows the run (docs/MONITORING.md).
Local testing only: masters listen on 127.0.0.1, without TLS.
"""

import argparse
import asyncio
import json
import os
import random
import secrets
import shutil
import socket
import sqlite3
import statistics
import subprocess
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path

import httpx
from alembic import command
from alembic.config import Config
from exam_core.enums import QuestionType
from exam_core.keys import KeyRole, PrivateKeyBundle, generate_key_bundle
from exam_core.package import PackageMeta, PackagePool, PackageWaveMeta, RosterEntry, seal_package
from exam_core.recipe import PoolEntry, Recipe, RecipeRule
from exam_core.student_auth import PasswordKind, generate_exam_password, hash_exam_password
from exam_core.wavecode import KdfParams, generate_wave_code
from exam_tools.sample_bank import generate_sample_bank
from exam_tools.simulate import Behaviour, StudentRun, random_answer, run_student
from master.controllers.packages import PackageImporter
from master.controllers.proctors import ProctorService
from master.serve import build_runtime
from master.settings import Settings

ROOT = Path(__file__).resolve().parents[1]
BIN = Path(sys.executable).parent
MONITORING = ROOT / "docker" / "monitoring"
TARGETS = MONITORING / "prometheus" / "masters" / "loadtest.yml"
PROCTOR_ADDRESS = "127.0.0.1"
PROCTOR_USER = "loadtest"
EXAM_ID = "loadtest"
DURATION_MINUTES = 60
PORTS = {"portal": 31000, "admin": 32000, "metrics": 33000}  # + lab number


@dataclass
class Lab:
    number: int
    lab_id: str
    folder: Path
    students: list[tuple[str, str]]  # (student ID, exam password), seat = index + 1
    code: str = ""
    package_id: str = ""
    env: dict[str, str] = field(default_factory=dict)
    process: subprocess.Popen | None = None
    runs: list[StudentRun] = field(default_factory=list)
    seal_seconds: float = 0.0
    mismatches: list[str] = field(default_factory=list)

    def pc(self, seat: int) -> str:
        return f"127.0.{100 + self.number}.{seat}"

    def port(self, kind: str) -> int:
        return PORTS[kind] + self.number

    def url(self, kind: str) -> str:
        return f"http://127.0.0.1:{self.port(kind)}"


def say(text: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {text}", flush=True)


# ---- setting up the labs ------------------------------------------------------------------------


def make_pool(questions: int) -> tuple[PackagePool, Recipe]:
    """A pool from the generated sample bank and a recipe drawing `questions` from it."""
    bank = generate_sample_bank()
    by_type: dict[QuestionType, list] = defaultdict(list)
    for authored in bank:
        by_type[authored.question.type].append(authored.question)
    word_bank = max(1, questions // 7)
    true_false = max(1, questions // 4)
    counts = [
        (QuestionType.MCQ, questions - word_bank - true_false),
        (QuestionType.TRUE_FALSE, true_false),
        (QuestionType.WORD_BANK, word_bank),
    ]
    rules, entries = [], []
    for index, (kind, count) in enumerate(counts):
        rules.append(RecipeRule(type=kind, count=count))
        entries += [PoolEntry(rule_index=index, question=q) for q in by_type[kind]]
    return PackagePool(entries=tuple(entries), images={}), Recipe(rules=tuple(rules))


def settings_for(lab: Lab, metrics_token: str | None) -> tuple[Settings, dict[str, str]]:
    keys_dir = lab.folder / "keys"
    values: dict[str, object] = {
        "DATA_DIR": lab.folder / "data",
        "LAB_ID": lab.lab_id,
        "LAB_CONFIG_PATH": lab.folder / "lab.yaml",
        "KEYS_PATH": keys_dir / "private.json",
        "DISTRIBUTOR_PUBLIC_KEY_PATH": keys_dir / "distributor.json",
        "PC_NETWORKS": [IPv4Network(f"127.0.{100 + lab.number}.0/24")],
        "ADMIN_ALLOWED_ADDRESSES": [IPv4Address(PROCTOR_ADDRESS)],
        "PORTAL_HOST": "127.0.0.1",
        "PORTAL_PORT": lab.port("portal"),
        "ADMIN_HOST": "127.0.0.1",
        "ADMIN_PORT": lab.port("admin"),
        "PROCTOR_COOKIE_SECURE": False,
        "PORTAL_COOKIE_SECURE": False,
        "MIN_KDF_OPSLIMIT": KdfParams.interactive().opslimit,
        "MIN_KDF_MEMLIMIT": KdfParams.interactive().memlimit,
        "LOG_FORMAT": "json",
    }
    if metrics_token:
        values |= {"METRICS_PORT": lab.port("metrics"), "METRICS_TOKEN": metrics_token}
    env = {
        f"MASTER_{k}": json.dumps([str(v) for v in val]) if isinstance(val, list) else str(val)
        for k, val in values.items()
    }
    return Settings(_env_file=None, **values), env


async def prepare_lab(
    lab: Lab,
    distributor: PrivateKeyBundle,
    pool: PackagePool,
    recipe: Recipe,
    hashes: dict[str, str],
    proctor_password: str,
    metrics_token: str | None,
) -> None:
    keys = generate_key_bundle(KeyRole.LAB_MASTER, lab.lab_id)
    keys_dir = lab.folder / "keys"
    keys_dir.mkdir(parents=True, mode=0o700)
    (keys_dir / "private.json").write_text(keys.model_dump_json())
    (keys_dir / "private.json").chmod(0o600)
    (keys_dir / "distributor.json").write_text(distributor.public().model_dump_json())
    seats = "".join(f"  {n}: {lab.pc(n)}\n" for n in range(1, len(lab.students) + 1))
    (lab.folder / "lab.yaml").write_text(f"lab_id: {lab.lab_id}\nseats:\n{seats}")

    now = datetime.now(UTC)
    lab.code = generate_wave_code()
    meta = PackageMeta(
        exam_id=EXAM_ID,
        exam_title="Load test exam",
        subject="CS101",
        lab_id=lab.lab_id,
        duration_seconds=DURATION_MINUTES * 60,
        recipe=recipe,
        waves=(PackageWaveMeta(number=1),),
        roster=tuple(
            RosterEntry(student_id=sid, name=f"Student {sid}", wave=1, password_hash=hashes[sid])
            for sid, _ in lab.students
        ),
    )
    data = await asyncio.to_thread(
        seal_package,
        meta=meta,
        pool=pool,
        lab_keys=keys.public(),
        distributor_keys=distributor,
        wave_codes={1: lab.code},
        valid_from=now - timedelta(hours=1),
        valid_until=now + timedelta(days=1),
        kdf=KdfParams.interactive(),
    )
    settings, lab.env = settings_for(lab, metrics_token)
    settings.DATA_DIR.mkdir(parents=True, mode=0o700)
    config = Config(str(ROOT / "apps/master/alembic.ini"))
    config.attributes["database_url"] = f"sqlite+aiosqlite:///{settings.sqlite_path}"
    await asyncio.to_thread(command.upgrade, config, "head")
    runtime = await build_runtime(settings)
    try:
        lab.package_id = (await PackageImporter(runtime).import_package(data)).package_id
        await ProctorService(runtime).add_local(PROCTOR_USER, "Load test", proctor_password)
    finally:
        await runtime.db.close()


def start_master(lab: Lab) -> None:
    log = (lab.folder / "master.log").open("ab")
    lab.process = subprocess.Popen(  # noqa: S603 - our own program, no shell
        [str(BIN / "lab-master")],
        env={**os.environ, **lab.env},
        stdout=log,
        stderr=subprocess.STDOUT,
        cwd=lab.folder,
    )


async def wait_until_up(labs: list[Lab], timeout: float = 60) -> None:
    deadline = time.monotonic() + timeout
    async with httpx.AsyncClient(timeout=2) as client:
        for lab in labs:
            while True:
                if lab.process and lab.process.poll() is not None:
                    raise SystemExit(f"{lab.lab_id}'s master exited; see {lab.folder}/master.log")
                try:
                    if (await client.get(f"{lab.url('portal')}/api/v1/health")).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                if time.monotonic() > deadline:
                    raise SystemExit(f"{lab.lab_id}'s master did not start in {timeout:.0f} s")
                await asyncio.sleep(0.3)


# ---- the proctor ---------------------------------------------------------------------------------


async def proctor(lab: Lab, password: str) -> httpx.AsyncClient:
    transport = httpx.AsyncHTTPTransport(local_address=PROCTOR_ADDRESS)
    client = httpx.AsyncClient(base_url=lab.url("admin"), transport=transport, timeout=60)
    signed = await client.post("/login", data={"username": PROCTOR_USER, "password": password})
    if signed.status_code != 303:
        raise SystemExit(f"{lab.lab_id}: proctor sign-in failed ({signed.status_code})")
    return client


async def wave_action(client: httpx.AsyncClient, lab: Lab, action: str, **extra: str) -> None:
    page = await client.get("/")
    token = page.text.split('name="csrf-token" content="')[1].split('"')[0]
    data = {"csrf_token": token, "package_id": lab.package_id, "wave": "1", **extra}
    response = await client.post(f"/waves/{action}", data=data)
    location = response.headers.get("location", "")
    if response.status_code != 303 or "error=" in location:
        raise SystemExit(f"{lab.lab_id}: {action} failed ({response.status_code} {location})")


# ---- the students --------------------------------------------------------------------------------


async def student(lab: Lab, seat: int, think: float, arrive: float, seed: int) -> StudentRun:
    rng = random.Random(f"{seed}:{lab.lab_id}:{seat}")
    await asyncio.sleep(rng.uniform(0, arrive))  # students sit down over the first minute

    async def pause() -> None:
        if think > 0:
            await asyncio.sleep(rng.uniform(0.5, 1.5) * think)

    transport = httpx.AsyncHTTPTransport(local_address=lab.pc(seat), retries=1)
    async with httpx.AsyncClient(
        base_url=lab.url("portal"), transport=transport, timeout=60
    ) as client:
        try:
            return await run_student(
                client,
                seat,
                Behaviour.SUBMIT,
                lambda q: random_answer(q, rng),
                pause=pause,
                credentials=lab.students[seat - 1],
            )
        except httpx.HTTPError as exc:
            return StudentRun(seat=seat, behaviour=Behaviour.SUBMIT, errors=[f"network: {exc}"])


def check_answers(lab: Lab) -> None:
    """Every answer a student was told was saved must be in the master's database."""
    conn = sqlite3.connect(f"file:{lab.folder / 'data' / 'master.db'}?mode=ro", uri=True)
    try:
        sessions = dict(conn.execute("SELECT student_id, id FROM sessions").fetchall())
        states = dict(conn.execute("SELECT student_id, state FROM sessions").fetchall())
        for run in lab.runs:
            if not run.student_id:
                continue
            stored = {
                qid: json.loads(answer)
                for qid, answer in conn.execute(
                    "SELECT question_id, answer FROM answers WHERE session_id = ?",
                    (sessions.get(run.student_id),),
                )
            }
            for qid, answer in run.saved.items():
                if stored.get(qid) != answer:
                    lab.mismatches.append(f"{run.student_id} {qid}")
            if states.get(run.student_id) != "submitted":
                lab.mismatches.append(f"{run.student_id} state {states.get(run.student_id)}")
    finally:
        conn.close()


# ---- the report ----------------------------------------------------------------------------------


def percentiles(values: list[float]) -> str:
    if not values:
        return "-"
    ordered = sorted(values)

    def at(p: float) -> float:
        return ordered[min(len(ordered) - 1, round(p * (len(ordered) - 1)))]

    return f"{statistics.median(ordered):7.0f} {at(0.95):7.0f} {at(0.99):7.0f} {ordered[-1]:7.0f}"


def report(labs: list[Lab], args: argparse.Namespace, wall: float) -> str:
    kinds: dict[str, list[float]] = defaultdict(list)
    for lab in labs:
        for run in lab.runs:
            for kind, values in run.latencies.items():
                kinds[kind].extend(values)
    runs = [r for lab in labs for r in lab.runs]
    saves = len(kinds.get("PUT /answers/{id}", []))
    lines = [
        f"# Load test: {len(labs)} labs x {args.seats} students ({len(runs)} at once)",
        "",
        f"{args.questions} questions each, about {args.think:g} s between answers, students "
        f"arriving over {args.arrive:g} s. One lab-master process per lab, on one machine "
        f"({os.cpu_count()} CPU threads). Run took {wall:.0f} s.",
        "",
        "## Response times (ms), every request of every student",
        "",
        "| request | count | median | p95 | p99 | max |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    order = [
        "POST /sign-in",
        "GET /status",
        "POST /start",
        "GET /exam",
        "PUT /answers/{id}",
        "POST /submit",
    ]
    for kind in order + sorted(set(kinds) - set(order)):
        if kind in kinds:
            p50, p95, p99, top = percentiles(kinds[kind]).split()
            lines.append(f"| `{kind}` | {len(kinds[kind])} | {p50} | {p95} | {p99} | {top} |")
    ok = [r for r in runs if r.ok and r.final_state == "submitted"]
    lines += [
        "",
        "## Outcome",
        "",
        f"- Students who finished and submitted without a problem: **{len(ok)} / {len(runs)}**",
        f"- Answer saves: {saves} ({saves / wall:.0f} per second overall, "
        f"{saves / wall / len(labs):.1f} per lab)",
        f"- Old writes correctly ignored: {sum(r.stale_ignored for r in runs)} / {len(runs)}",
        f"- Saved answers checked against each master's database: "
        f"**{sum(len(lab.mismatches) for lab in labs)} mismatches**",
        f"- Sealing each wave (close + seal, {args.seats} students' results): "
        + ", ".join(f"{lab.lab_id} {lab.seal_seconds:.1f} s" for lab in labs),
        "",
        "## Per lab",
        "",
        "| lab | submitted | answer save p95 (ms) | sign-in p95 (ms) | problems |",
        "|---|---:|---:|---:|---|",
    ]
    for lab in labs:
        lab_saves = [v for r in lab.runs for v in r.latencies.get("PUT /answers/{id}", [])]
        lab_signin = [v for r in lab.runs for v in r.latencies.get("POST /sign-in", [])]
        problems = [e for r in lab.runs for e in r.errors] + lab.mismatches
        lines.append(
            f"| {lab.lab_id} | {sum(r.final_state == 'submitted' for r in lab.runs)} / "
            f"{len(lab.runs)} | {percentiles(lab_saves).split()[1]} | "
            f"{percentiles(lab_signin).split()[1]} | {'; '.join(problems[:3]) or '-'} |"
        )
    return "\n".join(lines) + "\n"


# ---- main ------------------------------------------------------------------------------------------


def _port_free(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--labs", type=int, default=7)
    parser.add_argument("--seats", type=int, default=50)
    parser.add_argument("--questions", type=int, default=20)
    parser.add_argument("--think", type=float, default=1.0, help="seconds between answers")
    parser.add_argument("--arrive", type=float, default=30.0, help="students sit down over this")
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--out", type=Path, default=ROOT / "var" / "loadtest")
    parser.add_argument("--metrics", action="store_true", help="expose metrics for Prometheus")
    args = parser.parse_args()
    args.out = args.out.resolve()
    if not 1 <= args.labs <= 50 or not 1 <= args.seats <= 250:
        raise SystemExit("--labs 1..50, --seats 1..250")
    busy = [
        PORTS[k] + n for n in range(1, args.labs + 1) for k in PORTS if not _port_free(PORTS[k] + n)
    ]
    if busy:
        raise SystemExit(f"ports in use: {busy[:5]} (another load test still running?)")

    shutil.rmtree(args.out, ignore_errors=True)
    args.out.mkdir(parents=True, mode=0o700)
    metrics_token = None
    if args.metrics:
        token_file = MONITORING / "secrets" / "master_metrics_token"
        if not token_file.exists():
            raise SystemExit("run scripts/monitoring_secrets.py first (it makes the token)")
        metrics_token = token_file.read_text().strip()

    labs = [
        Lab(
            number=n,
            lab_id=f"lab-9{n:02d}",
            folder=args.out / f"lab-9{n:02d}",
            students=[
                (f"LT{n:02d}{s:03d}", generate_exam_password()) for s in range(1, args.seats + 1)
            ],
        )
        for n in range(1, args.labs + 1)
    ]
    say(f"preparing {len(labs)} labs x {args.seats} students in {args.out}")
    with ThreadPoolExecutor() as pool_threads:  # one Argon2 hash per student
        everyone = [s for lab in labs for s in lab.students]
        hashed = pool_threads.map(
            lambda s: hash_exam_password(s[1], PasswordKind.GENERATED), everyone
        )
        hashes = {sid: h for (sid, _), h in zip(everyone, hashed, strict=True)}
    distributor = generate_key_bundle(KeyRole.DISTRIBUTOR, "distributor")
    pool, recipe = make_pool(args.questions)
    proctor_password = secrets.token_urlsafe(18)
    for lab in labs:
        lab.folder.mkdir(mode=0o700)
        await prepare_lab(lab, distributor, pool, recipe, hashes, proctor_password, metrics_token)

    if args.metrics:
        TARGETS.write_text(
            "".join(
                f"- targets: ['127.0.0.1:{lab.port('metrics')}']\n  labels: {{lab: {lab.lab_id}}}\n"
                for lab in labs
            )
        )

    say("starting the masters")
    for lab in labs:
        start_master(lab)
    try:
        await wait_until_up(labs)
        proctors = {lab.lab_id: await proctor(lab, proctor_password) for lab in labs}
        for lab in labs:
            await wave_action(proctors[lab.lab_id], lab, "open", code=lab.code)
        say(f"waves open; {args.labs * args.seats} students start now")
        started = time.monotonic()

        async def lab_students(lab: Lab) -> None:
            lab.runs = list(
                await asyncio.gather(
                    *(
                        student(lab, seat, args.think, args.arrive, args.seed)
                        for seat in range(1, args.seats + 1)
                    )
                )
            )

        await asyncio.gather(*(lab_students(lab) for lab in labs))
        wall = time.monotonic() - started
        say(f"students done in {wall:.0f} s; closing and sealing")
        for lab in labs:
            sealed = time.monotonic()
            await wave_action(proctors[lab.lab_id], lab, "close")
            await wave_action(proctors[lab.lab_id], lab, "seal")
            lab.seal_seconds = time.monotonic() - sealed
        for client in proctors.values():
            await client.aclose()
        for lab in labs:
            check_answers(lab)
    finally:
        for lab in labs:
            if lab.process and lab.process.poll() is None:
                lab.process.terminate()
        for lab in labs:
            if lab.process:
                try:
                    lab.process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    lab.process.kill()
        if args.metrics:
            TARGETS.unlink(missing_ok=True)
    text = report(labs, args, wall)
    (args.out / "report.md").write_text(text)
    print("\n" + text)
    print(f"report: {args.out / 'report.md'}")
    failed = any(not r.ok for lab in labs for r in lab.runs) or any(lab.mismatches for lab in labs)
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    asyncio.run(main())
