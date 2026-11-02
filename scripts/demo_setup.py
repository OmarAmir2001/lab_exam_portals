"""Build a complete local demo: keys, CA, certificates, users, banks, recipes, labs, exams.

    docker compose -f docker/compose.dev.yml up -d --wait
    uv run python scripts/demo_setup.py            # first time
    uv run python scripts/demo_setup.py --reset    # wipe the demo and start again

Everything it makes is synthetic and for local testing only:
- var/dev/                       keys, CA, certificates, lab configs, master data (gitignored)
- apps/distributor/.env          filled for the demo (gitignored; an existing one is kept as .env.bak)
- apps/master/.env               the master for lab-101 (gitignored)
- var/dev/labs/lab-102/master.env  the second lab's master
- notes/DEMO_ACCESS.md           logins, URLs, student IDs and the wave codes (gitignored)

It goes through the real controllers, so the demo data passes the same checks as real use.
"""

import argparse
import asyncio
import io
import os
import secrets
import shutil
import socket
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from alembic import command
from alembic.config import Config
from distributor.controllers.auth import AuthController
from distributor.controllers.banks import BankController, UploadFiles
from distributor.controllers.exams import ExamController
from distributor.controllers.labs import LabController
from distributor.controllers.recipes import RecipeController
from distributor.db import open_database
from distributor.enums import UserRole
from distributor.models.repositories import ProctorRepo, SubjectRepo, UserRepo
from distributor.security import Passwords
from distributor.settings import Settings
from exam_core.enums import Difficulty, QuestionType
from exam_core.keys import KeyRole
from exam_core.recipe import Recipe, RecipeRule
from exam_core.spreadsheet.template import build_template
from exam_tools import keygen
from exam_tools.ca import CA_CERT_FILE, CRL_FILE, CertificateAuthority, CertKind, create_tls_request
from exam_tools.sample_bank import CHAPTERS, generate_sample_bank
from exam_tools.settings import ToolSettings
from openpyxl import Workbook, load_workbook

ROOT = Path(__file__).resolve().parents[1]
DEV = ROOT / "var" / "dev"
DEV_DB = "postgresql+asyncpg://exam:exam-dev-only@127.0.0.1:55433/exam_dev"
PASSWORD = "demo-pass-2026"
WEB_PORT, SYNC_PORT = 8000, 8443

LABS = {
    "lab-101": {
        "name": "Lab 101",
        "seats": {1: "127.0.0.11", 2: "127.0.0.12", 3: "127.0.0.13", 4: "127.0.0.14"},
        "network": "127.0.0.8/29",  # .8-.15: the seats plus .15 to try approving a new PC
        "portal": 18101,
        "admin": 19101,
    },
    "lab-102": {
        "name": "Lab 102",
        "seats": {1: "127.0.1.11", 2: "127.0.1.12", 3: "127.0.1.13"},
        "network": "127.0.1.8/29",
        "portal": 18102,
        "admin": 19102,
    },
}
USERS = [  # (username, display name, role, subjects)
    ("coordinator", "Exam Coordinator", UserRole.ADMIN, []),
    ("dr.amal", "Dr. Amal Hassan", UserRole.DOCTOR, ["CS101"]),
    ("dr.omar", "Dr. Omar Farouk", UserRole.DOCTOR, ["IS201"]),
    ("dr.sara", "Dr. Sara Youssef", UserRole.DOCTOR, ["CS101", "IS201"]),
]
SUBJECTS = {"CS101": "Introduction to Programming", "IS201": "Database Systems"}
STUDENTS = {  # synthetic names only
    "lab-101": [
        ("2026101", "أحمد علي"),
        ("2026102", "Mona Hassan"),
        ("2026103", "يوسف محمود"),
        ("2026104", "Laila Samir"),
        ("2026105", "كريم عادل"),
        ("2026106", "Nour Tarek"),
    ],
    "lab-102": [("2026201", "سلمى إبراهيم"), ("2026202", "Omar Khaled"), ("2026203", "هدى مصطفى")],
}


def _running_apps() -> list[int]:
    """Demo ports something is listening on. Rebuilding under running apps leaves them holding
    the old keys and CA, and every sync then fails with 401 or a TLS error."""
    ports = [WEB_PORT, SYNC_PORT] + [
        p for lab in LABS.values() for p in (lab["portal"], lab["admin"])
    ]
    busy = []
    for port in ports:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                busy.append(port)
        except OSError:
            continue
    return busy


def _reachable() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", 55433), timeout=1):
            return True
    except OSError:
        return False


def _migrate_distributor(url: str, reset: bool) -> None:
    config = Config(str(ROOT / "apps/distributor/alembic.ini"))
    config.attributes["database_url"] = url
    if reset:
        command.downgrade(config, "base")
    command.upgrade(config, "head")


def _migrate_master(data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    config = Config(str(ROOT / "apps/master/alembic.ini"))
    config.attributes["database_url"] = f"sqlite+aiosqlite:///{data_dir / 'master.db'}"
    command.upgrade(config, "head")


def _issue(ca: CertificateAuthority, out: Path, kind: CertKind, subject: str, **sans) -> Path:
    csr = create_tls_request(subject, out)
    cert_pem, _ = ca.sign_csr(csr.read_bytes(), kind, subject, **sans)
    cert = out / "tls.crt"
    cert.write_bytes(cert_pem)
    return cert


def make_files() -> dict:
    """Keys, the private CA and every certificate the demo needs."""
    tools = ToolSettings()
    ca = CertificateAuthority.initialize(DEV / "ca", tools)
    dist = DEV / "distributor"
    keygen.generate_keys(KeyRole.DISTRIBUTOR, None, dist / "keys")
    _issue(
        ca,
        dist / "tls",
        CertKind.SERVER,
        "distributor",
        dns_names=["localhost"],
        ip_addresses=["127.0.0.1"],
    )
    labs = {}
    for lab_id, lab in LABS.items():
        base = DEV / "labs" / lab_id
        public = keygen.generate_keys(KeyRole.LAB_MASTER, lab_id, base / "keys")
        _issue(ca, base / "tls", CertKind.LAB_CLIENT, lab_id)
        shutil.copy(dist / "keys" / keygen.PUBLIC_KEYS_FILE, base / "keys" / "distributor.json")
        (base / "lab.yaml").write_text(
            f"lab_id: {lab_id}\nseats:\n"
            + "".join(f"  {seat}: {ip}\n" for seat, ip in lab["seats"].items()),
            encoding="utf-8",
        )
        labs[lab_id] = public
    return {"ca": ca, "labs": labs}


def distributor_env() -> dict[str, str]:
    dist = DEV / "distributor"
    return {
        "DISTRIBUTOR_DATABASE_URL": DEV_DB,
        "DISTRIBUTOR_DISTRIBUTOR_KEYS_PATH": str(dist / "keys/private.json"),
        "DISTRIBUTOR_DB_POOL_SIZE": "5",
        "DISTRIBUTOR_DB_MAX_OVERFLOW": "5",
        "DISTRIBUTOR_DB_STATEMENT_TIMEOUT_MS": "30000",
        "DISTRIBUTOR_WEB_HOST": "127.0.0.1",
        "DISTRIBUTOR_WEB_PORT": str(WEB_PORT),
        "DISTRIBUTOR_WEB_ALLOWED_NETWORKS": '["127.0.0.0/8","::1/128","10.0.0.0/8","172.16.0.0/12","192.168.0.0/16"]',
        "DISTRIBUTOR_JWT_SECRET": secrets.token_urlsafe(48),
        "DISTRIBUTOR_ACCESS_TOKEN_MINUTES": "15",
        "DISTRIBUTOR_SESSION_COOKIE_NAME": "exam_session",
        "DISTRIBUTOR_REFRESH_COOKIE_NAME": "exam_refresh",
        "DISTRIBUTOR_SESSION_COOKIE_SECURE": "false",  # plain http on localhost (demo only)
        "DISTRIBUTOR_SESSION_TTL_MINUTES": "480",
        "DISTRIBUTOR_LOGIN_MAX_FAILURES": "5",
        "DISTRIBUTOR_LOGIN_FAILURE_WINDOW_MINUTES": "15",
        "DISTRIBUTOR_ARGON2_TIME_COST": "3",
        "DISTRIBUTOR_ARGON2_MEMORY_COST_KIB": "65536",
        "DISTRIBUTOR_ARGON2_PARALLELISM": "1",
        "DISTRIBUTOR_IMPORT_XLSX_MAX_BYTES": "5242880",
        "DISTRIBUTOR_IMPORT_ZIP_MAX_BYTES": "52428800",
        "DISTRIBUTOR_IMPORT_MAX_ROWS_PER_SHEET": "1000",
        "DISTRIBUTOR_POOL_FACTOR": "2.5",
        "DISTRIBUTOR_WAVE_KDF_OPSLIMIT": "3",
        "DISTRIBUTOR_WAVE_KDF_MEMLIMIT": "268435456",
        "DISTRIBUTOR_SYNC_HOST": "127.0.0.1",
        "DISTRIBUTOR_SYNC_PORT": str(SYNC_PORT),
        "DISTRIBUTOR_SYNC_TLS_CERT": str(dist / "tls/tls.crt"),
        "DISTRIBUTOR_SYNC_TLS_KEY": str(dist / "tls/tls.key"),
        "DISTRIBUTOR_SYNC_TLS_CA": str(DEV / "ca" / CA_CERT_FILE),
        "DISTRIBUTOR_SYNC_TLS_CRL": str(DEV / "ca" / CRL_FILE),
        "DISTRIBUTOR_SYNC_MAX_CLOCK_SKEW_SECONDS": "300",
        "DISTRIBUTOR_SYNC_RATE_LIMIT_PER_MINUTE": "60",
        "DISTRIBUTOR_RESULTS_MAX_BYTES": "20971520",
        # the exam engine fetches synthetic students until the institute's roster API exists
        "DISTRIBUTOR_ROSTER_SOURCE": "simulated",
        "DISTRIBUTOR_ROSTER_SIMULATED_STUDENTS": "6",
    }


def master_env(lab_id: str) -> dict[str, str]:
    base = DEV / "labs" / lab_id
    lab = LABS[lab_id]
    return {
        "MASTER_DATA_DIR": str(base / "data"),
        "MASTER_LAB_ID": lab_id,
        "MASTER_LAB_CONFIG_PATH": str(base / "lab.yaml"),
        "MASTER_KEYS_PATH": str(base / "keys/private.json"),
        "MASTER_DISTRIBUTOR_PUBLIC_KEY_PATH": str(base / "keys/distributor.json"),
        "MASTER_ADMIN_ALLOWED_ADDRESSES": '["127.0.0.1"]',
        "MASTER_PC_NETWORKS": f'["{lab["network"]}"]',
        "MASTER_DISTRIBUTOR_URL": f"https://127.0.0.1:{SYNC_PORT}",
        "MASTER_SYNC_TLS_CERT": str(base / "tls/tls.crt"),
        "MASTER_SYNC_TLS_KEY": str(base / "tls/tls.key"),
        "MASTER_SYNC_TLS_CA": str(DEV / "ca" / CA_CERT_FILE),
        "MASTER_SYNC_INTERVAL_SECONDS": "60",
        "MASTER_SYNC_BACKOFF_MAX_SECONDS": "300",
        "MASTER_SYNC_TIMEOUT_SECONDS": "30",
        "MASTER_PACKAGE_MAX_BYTES": "52428800",
        "MASTER_MIN_KDF_OPSLIMIT": "2",
        "MASTER_MIN_KDF_MEMLIMIT": "67108864",
        "MASTER_PORTAL_HOST": "0.0.0.0",  # every 127.x address reaches it (simulated PCs)
        "MASTER_PORTAL_PORT": str(lab["portal"]),
        "MASTER_ADMIN_HOST": "127.0.0.1",
        "MASTER_ADMIN_PORT": str(lab["admin"]),
        "MASTER_TLS_CERT": "",  # demo: plain http on the lab side (a warning is logged)
        "MASTER_TLS_KEY": "",
        "MASTER_GRACE_SECONDS": "5",
        "MASTER_LATE_START_MINUTES": "10",
        "MASTER_TICK_SECONDS": "2",
        "MASTER_CLOCK_JUMP_WARN_SECONDS": "2",
        "MASTER_ANSWER_MAX_BYTES": "16384",
        "MASTER_PROCTOR_COOKIE_SECURE": "false",  # the demo's admin port is plain http
        "MASTER_PORTAL_COOKIE_SECURE": "false",  # and so is its portal
    }


def write_env(path: Path, values: dict[str, str], header: str) -> None:
    backup = path.parent / f"{path.name}.bak"  # not with_suffix(): ".env" has no suffix
    if path.exists() and path.read_text() and not backup.exists():
        shutil.copy(path, backup)  # keep the first one; never overwrite an earlier backup
    lines = [
        f"# {header}",
        "# Generated by scripts/demo_setup.py for LOCAL DEMO USE ONLY. Never commit.",
        "",
    ]
    lines += [
        f"{key}={_quote(value)}" if value else f"# {key}=    (unset on purpose for the demo)"
        for key, value in values.items()
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    path.chmod(0o600)


def _quote(value: str) -> str:
    return f"'{value}'" if value.startswith("[") else (f'"{value}"' if value else "")


def _mistakes_file() -> bytes:
    """A CS101 upload with five planted mistakes, left pending so the report page has content."""
    bank = [
        q for q in generate_sample_bank(seed=99, per_chapter=6) if q.question.subject == "CS101"
    ]
    data = build_template(
        "CS101", list(QuestionType), CHAPTERS, [(q, None) for q in bank], include_ids=False
    )
    wb = load_workbook(io.BytesIO(data))
    mcq, tf, words = wb["MCQ"], wb["True-False"], wb["Word bank"]
    header = {ws.title: [c.value for c in ws[1]] for ws in (mcq, tf, words)}
    mcq.cell(row=2, column=header["MCQ"].index("Question") + 1).value = None
    mcq.cell(row=3, column=header["MCQ"].index("Correct") + 1).value = "F"
    mcq.cell(row=4, column=header["MCQ"].index("Difficulty") + 1).value = "very hard"
    tf.cell(row=2, column=header["True-False"].index("Correct") + 1).value = "maybe"
    words.cell(row=2, column=header["Word bank"].index("Sentence") + 1).value = "Only [1] and [3]"
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _roster(rows: list[tuple[str, str]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(["student_id", "name"])  # no wave column: waves are filled by seat count
    for row in rows:
        ws.append(list(row))
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


async def seed(settings: Settings, publics: dict) -> dict:
    db = open_database(settings)
    passwords = Passwords(settings)
    keys = keygen.load_private_keys(DEV / "distributor/keys/private.json")
    try:
        for code, title in SUBJECTS.items():
            async with db.sessionmaker() as session, session.begin():
                await SubjectRepo(session).create(code, title, CHAPTERS)
        for username, name, role, subjects in USERS:
            async with db.sessionmaker() as session:
                await AuthController(session, settings, passwords).create_user(
                    username, name, PASSWORD, role
                )
            async with db.sessionmaker() as session, session.begin():
                user = await UserRepo(session).by_username(username)
                for code in subjects:
                    subject = await SubjectRepo(session).by_code(code)
                    await SubjectRepo(session).add_owner(subject.id, user.id)

        async def actor(username: str):
            async with db.sessionmaker() as session:
                return await UserRepo(session).by_username(username)

        async def subject(code: str):
            async with db.sessionmaker() as session:
                return await SubjectRepo(session).by_code(code)

        for code, owner in (("CS101", "dr.amal"), ("IS201", "dr.omar")):
            bank = [q for q in generate_sample_bank(per_chapter=12) if q.question.subject == code]
            xlsx = build_template(
                code, list(QuestionType), CHAPTERS, [(q, None) for q in bank], include_ids=False
            )
            async with db.sessionmaker() as session:
                banks = BankController(session, settings)
                upload = await banks.create_upload(
                    await subject(code),
                    await actor(owner),
                    UploadFiles(f"{code}_bank.xlsx", xlsx, None),
                )
                await banks.approve(await subject(code), upload.id, await actor(owner))
        async with db.sessionmaker() as session:
            await BankController(session, settings).create_upload(
                await subject("CS101"),
                await actor("dr.amal"),
                UploadFiles("CS101_new_questions_with_mistakes.xlsx", _mistakes_file(), None),
            )

        recipes = [
            (
                "CS101",
                "dr.amal",
                "Midterm",
                True,
                (
                    RecipeRule(type=QuestionType.MCQ, count=3),
                    RecipeRule(type=QuestionType.TRUE_FALSE, chapter=1, count=1),
                    RecipeRule(type=QuestionType.WORD_BANK, count=1),
                ),
            ),
            (
                "CS101",
                "dr.amal",
                "Quick check",
                True,
                (
                    RecipeRule(type=QuestionType.MCQ, difficulty=Difficulty.EASY, count=1),
                    RecipeRule(type=QuestionType.TRUE_FALSE, count=1),
                ),
            ),
            (
                "IS201",
                "dr.omar",
                "Quiz 1",
                False,
                (
                    RecipeRule(type=QuestionType.MCQ, chapter=2, count=2),
                    RecipeRule(type=QuestionType.TRUE_FALSE, count=2),
                ),
            ),
        ]
        for code, owner, name, approve, rules in recipes:
            async with db.sessionmaker() as session:
                controller = RecipeController(session, settings)
                row = await controller.save(
                    await subject(code), await actor(owner), name, Recipe(rules=rules)
                )
                if approve:
                    await controller.approve(await subject(code), row.id, await actor(owner))

        for lab_id, lab in LABS.items():
            async with db.sessionmaker() as session:
                labs = LabController(session)
                await labs.save_lab(lab_id, lab["name"], len(lab["seats"]), "demo")
                public = publics[lab_id]
                await labs.enroll(
                    public, public.signing_fingerprint, public.encryption_fingerprint, "demo"
                )
            # a coordinator-managed proctor per lab: the master gets it on its next sync
            username = f"proctor.{lab_id.removeprefix('lab-')}"
            async with db.sessionmaker() as session:
                user = await AuthController(session, settings, passwords).create_user(
                    username, f"Proctor of {lab['name']}", PASSWORD, UserRole.PROCTOR
                )
            async with db.sessionmaker() as session, session.begin():
                await ProctorRepo(session).set_labs(user.id, [lab_id])

        now = datetime.now(UTC)
        exams = [
            ("cs101-midterm", "Midterm", "CS101 Midterm", 15, list(LABS)),
            ("cs101-quick", "Quick check", "CS101 Quick check (3 minutes)", 3, ["lab-101"]),
        ]
        for exam_id, recipe, title, minutes, lab_ids in exams:
            async with db.sessionmaker() as session:
                await ExamController(session, settings).create(
                    exam_id=exam_id,
                    subject_code="CS101",
                    recipe_name=recipe,
                    title=title,
                    duration_seconds=minutes * 60,
                    valid_from=now - timedelta(hours=1),
                    valid_until=now + timedelta(days=14),
                    lab_ids=lab_ids,
                )
            for lab_id in lab_ids:
                rows = STUDENTS[lab_id] if exam_id == "cs101-midterm" else STUDENTS[lab_id][:3]
                async with db.sessionmaker() as session:
                    await ExamController(session, settings).import_roster(
                        exam_id, lab_id, _roster(rows), "demo"
                    )
            async with db.sessionmaker() as session:
                await ExamController(session, settings).build_packages(exam_id, keys, "demo")
            async with db.sessionmaker() as session:
                await ExamController(session, settings).publish(exam_id, "demo")

        codes = {}
        for exam_id, *_ in exams:
            async with db.sessionmaker() as session:
                codes[exam_id] = await ExamController(session, settings).wave_codes(exam_id, "demo")
        return {"codes": codes, "exams": exams}
    finally:
        await db.close()


def access_doc(seeded: dict, publics: dict) -> str:
    out = [
        "# Demo access (generated by scripts/demo_setup.py; local testing only)",
        "",
        f"Generated {datetime.now(UTC):%Y-%m-%d %H:%M} UTC. Re-running `demo_setup.py --reset` makes new keys and wave codes.",
        "Everything here is synthetic. Never use these passwords or keys for anything real.",
        "",
        "## Web pages",
        "",
        "| What | URL | Notes |",
        "|---|---|---|",
        f"| Doctors' pages (distributor) | http://127.0.0.1:{WEB_PORT} | sign in as a doctor below |",
    ]
    for lab in LABS.values():
        out.append(
            f"| Proctor screen, {lab['name']} | http://127.0.0.1:{lab['admin']} | only from 127.0.0.1 |"
        )
    out += [
        "",
        f"## Accounts (password for all: `{PASSWORD}`)",
        "",
        "| Username | Role | Subjects | How to use it |",
        "|---|---|---|---|",
        "| `coordinator` | admin | - | web Admin console at http://localhost:8000/admin (or the "
        "`distributor-admin` CLI). Sensitive actions (publish, wave codes, ...) ask for this "
        "password again |",
        "| `dr.amal` | doctor | CS101 | 48 approved questions; one **pending upload with 5 mistakes** to review; recipes *Midterm* and *Quick check* (approved) |",
        "| `dr.omar` | doctor | IS201 | 48 approved questions; recipe *Quiz 1* (draft: try *Check* and *Approve*) |",
        "| `dr.sara` | doctor | CS101, IS201 | sees both subjects |",
        "| `proctor.101`, `proctor.102` | proctor | lab-101, lab-102 | sign in on that lab's proctor screen once its master has synced (People page: add or remove proctors) |",
        "| `proctor` | local proctor | every lab | an emergency account the demo launcher puts on each master, for before the first sync |",
        "",
        "## Exams (published; valid for 14 days from setup)",
        "",
    ]
    for exam_id, recipe, title, minutes, lab_ids in seeded["exams"]:
        out.append(
            f"### {title}: `{exam_id}`, {minutes} minutes, recipe *{recipe}*, labs {', '.join(lab_ids)}"
        )
        out.append("")
        out.append("| Lab | Wave | Wave code (give to the proctor just before the wave) |")
        out.append("|---|---|---|")
        for lab_id, wave, code in seeded["codes"][exam_id]:
            out.append(f"| {lab_id} | {wave} | `{code}` |")
        out.append("")
    out += ["## Students and simulated PCs", ""]
    for lab_id, lab in LABS.items():
        out.append(f"**{lab['name']}** ({len(lab['seats'])} seats). Students:")
        out.append("")
        for student_id, name in STUDENTS[lab_id]:
            out.append(f"- `{student_id}`: {name}")
        out.append("")
        out.append("Seats are simulated PCs; each is one loopback address:")
        out.append("")
        out.append("| Seat | PC address | Portal (for `scripts/demo_student.py`) |")
        out.append("|---|---|---|")
        for seat, ip in lab["seats"].items():
            out.append(
                f"| {seat} | `{ip}` | `--portal http://127.0.0.1:{lab['portal']} --pc {ip}` |"
            )
        out.append("")
    out += [
        "Waves were filled by seat count: lab-101 has 4 seats, so its 6 midterm students are in 2 waves "
        "(the first 4 IDs in wave 1, the rest in wave 2).",
        "",
        "## Lab key fingerprints (as an admin would read them off the master's screen)",
        "",
    ]
    for lab_id, public in publics.items():
        out.append(f"- {lab_id}: signing `{public.signing_fingerprint}`")
    out.append("")
    return "\n".join(out)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--reset", action="store_true", help="delete the existing demo first")
    args = parser.parse_args()
    if not _reachable():
        print(
            "The demo database is not running. Start it with:\n"
            "  docker compose -f docker/compose.dev.yml up -d --wait",
            file=sys.stderr,
        )
        return 2
    busy = _running_apps()
    if busy:
        print(
            f"Stop the demo apps first (Ctrl+C in their terminals): something is listening on "
            f"{', '.join(map(str, busy))}. Running apps would keep the old keys and certificates.",
            file=sys.stderr,
        )
        return 2
    if DEV.exists():
        if not args.reset:
            print(
                f"{DEV} already exists. Use --reset to delete the demo and build it again.",
                file=sys.stderr,
            )
            return 2
        shutil.rmtree(DEV)

    print("1/5 keys, private CA and certificates ...")
    files = make_files()
    print("2/5 .env files ...")
    env = distributor_env()  # once: it holds a freshly generated token secret
    write_env(ROOT / "apps/distributor/.env", env, "Distributor (demo)")
    write_env(ROOT / "apps/master/.env", master_env("lab-101"), "Lab master for lab-101 (demo)")
    for lab_id in LABS:
        write_env(
            DEV / "labs" / lab_id / "master.env", master_env(lab_id), f"Lab master for {lab_id}"
        )
    print("3/5 database migrations (distributor + one SQLite file per lab) ...")
    _migrate_distributor(DEV_DB, reset=args.reset)
    for lab_id in LABS:
        _migrate_master(DEV / "labs" / lab_id / "data")
    print(
        "4/5 users, subjects, banks, recipes, labs, exams, rosters, packages (about a minute) ..."
    )
    os.environ.update(env)  # read exactly as the apps will read their .env
    settings = Settings(_env_file=None)
    seeded = asyncio.run(seed(settings, files["labs"]))
    print("5/5 notes/DEMO_ACCESS.md ...")
    (ROOT / "notes/DEMO_ACCESS.md").write_text(access_doc(seeded, files["labs"]), encoding="utf-8")
    print("\nDone. Logins, URLs and wave codes: notes/DEMO_ACCESS.md. How to run: notes/RUNBOOK.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
