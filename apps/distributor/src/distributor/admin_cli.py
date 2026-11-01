"""`distributor-admin`: the exam coordinator's commands (accounts, subjects, labs, exams).

Kept as a CLI for the MVP: these are rare, sensitive actions done by one or two people, and a
CLI on the server keeps them off the network entirely. Doctors use the web pages.
"""

import argparse
import asyncio
import getpass
import sys
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from exam_core.archive import ArchiveFacts, RestoreKey, load_restore_public
from exam_core.keys import PublicKeyBundle
from nacl.signing import VerifyKey
from pydantic import ValidationError
from sqlalchemy import text

from distributor.backup import (
    BackupError,
    export_database,
    latest_archive,
    restore_database,
    restore_test,
    verify_archive_file,
)
from distributor.controllers.auth import AuthController
from distributor.controllers.exams import ExamController, ExamError
from distributor.controllers.labs import LabController, LabError
from distributor.db import open_database
from distributor.enums import UserRole
from distributor.keys import KeyFileError, load_distributor_keys
from distributor.models.repositories import SubjectRepo, UserRepo
from distributor.security import Passwords
from distributor.settings import Settings, get_settings

ACTOR = "cli"
EXIT_ERROR = 2


def _read_password(prompt: str) -> str:
    if sys.stdin.isatty():
        first = getpass.getpass(prompt)
        if getpass.getpass("Repeat: ") != first:
            raise ValueError("the passwords do not match")
        return first
    return sys.stdin.readline().rstrip("\n")


def _datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError("include a time zone, e.g. 2026-11-01T08:00+02:00")
    return parsed


async def _create_user(settings: Settings, args: argparse.Namespace) -> None:
    db = open_database(settings)
    try:
        async with db.sessionmaker() as session:
            user = await AuthController(session, settings, Passwords(settings)).create_user(
                args.username, args.name, _read_password("Password: "), UserRole(args.role)
            )
        print(f"created {user.role.value} {user.username!r}")
    finally:
        await db.close()


async def _create_subject(settings: Settings, args: argparse.Namespace) -> None:
    chapters = [int(c) for c in args.chapters.split(",") if c.strip()]
    db = open_database(settings)
    try:
        async with db.sessionmaker() as session, session.begin():
            if await SubjectRepo(session).by_code(args.code):
                raise ValueError(f"subject {args.code!r} already exists")
            await SubjectRepo(session).create(args.code, args.title, chapters)
        print(f"created subject {args.code} with chapters {chapters}")
    finally:
        await db.close()


async def _assign_subject(settings: Settings, args: argparse.Namespace) -> None:
    db = open_database(settings)
    try:
        async with db.sessionmaker() as session, session.begin():
            subject = await SubjectRepo(session).by_code(args.code)
            user = await UserRepo(session).by_username(args.username)
            if subject is None or user is None:
                raise ValueError("unknown subject or user")
            await SubjectRepo(session).add_owner(subject.id, user.id)
        print(f"{args.username} now owns {args.code}")
    finally:
        await db.close()


async def _with_session(settings: Settings, work: Callable[[Any], Awaitable[None]]) -> None:
    db = open_database(settings)
    try:
        async with db.sessionmaker() as session:
            await work(session)
    finally:
        await db.close()


async def _add_lab(settings: Settings, args: argparse.Namespace) -> None:
    async def work(session: Any) -> None:
        await LabController(session).save_lab(args.id, args.name, args.seats, ACTOR)
        print(f"lab {args.id} saved ({args.seats} seats)")

    await _with_session(settings, work)


async def _enroll_lab(settings: Settings, args: argparse.Namespace) -> None:
    bundle = PublicKeyBundle.model_validate_json(Path(args.bundle).read_bytes())

    async def work(session: Any) -> None:
        added = await LabController(session).enroll(
            bundle, args.signing_fingerprint, args.encryption_fingerprint, ACTOR
        )
        print(
            f"lab {bundle.owner_id} "
            + ("enrolled" if added else "was already enrolled with these keys")
        )

    await _with_session(settings, work)


async def _revoke_lab(settings: Settings, args: argparse.Namespace) -> None:
    async def work(session: Any) -> None:
        count = await LabController(session).revoke(args.id, ACTOR)
        print(f"revoked {count} enrollment(s) for {args.id}; also revoke its TLS certificate")

    await _with_session(settings, work)


async def _list_labs(settings: Settings, args: argparse.Namespace) -> None:
    async def work(session: Any) -> None:
        for lab, enrollment in await LabController(session).list():
            state = "enrolled" if enrollment else "NOT enrolled"
            print(f"{lab.id:<16} {lab.seat_count:>3} seats  {state}  {lab.name}")

    await _with_session(settings, work)


async def _create_exam(settings: Settings, args: argparse.Namespace) -> None:
    async def work(session: Any) -> None:
        await ExamController(session, settings).create(
            exam_id=args.id,
            subject_code=args.subject,
            recipe_name=args.recipe,
            title=args.title,
            duration_seconds=args.minutes * 60,
            valid_from=args.valid_from,
            valid_until=args.valid_until,
            lab_ids=[lab.strip() for lab in args.labs.split(",") if lab.strip()],
        )
        print(f"exam {args.id} created")

    await _with_session(settings, work)


async def _import_roster(settings: Settings, args: argparse.Namespace) -> None:
    data = Path(args.file).read_bytes()

    async def work(session: Any) -> None:
        count = await ExamController(session, settings).import_roster(
            args.exam, args.lab, data, ACTOR
        )
        print(f"{count} students imported for {args.lab}; rebuild the packages")

    await _with_session(settings, work)


async def _build(settings: Settings, args: argparse.Namespace) -> None:
    keys = load_distributor_keys(settings.DISTRIBUTOR_KEYS_PATH)

    async def work(session: Any) -> None:
        report = await ExamController(session, settings).build_packages(args.exam, keys, ACTOR)
        for lab in report.labs:
            print(
                f"{lab.lab_id}: package {lab.package_id}, {lab.questions} questions in the pool, "
                f"{lab.students} students in {lab.waves} wave(s)"
            )
            for warning in lab.warnings:
                print(f"  warning: {warning.message}")
        for warning in report.overlap_warnings:
            print(f"warning: {warning}")
        print("built; run `publish` when ready")

    await _with_session(settings, work)


async def _publish(settings: Settings, args: argparse.Namespace) -> None:
    async def work(session: Any) -> None:
        count = await ExamController(session, settings).publish(args.exam, ACTOR)
        print(f"published {count} package(s); masters pick them up on their next sync")

    await _with_session(settings, work)


def _passphrase(args: argparse.Namespace, *, new: bool) -> str:
    """From --passphrase-file (automated restore tests), else the prompt (twice for a new key)."""
    if getattr(args, "passphrase_file", None):
        return Path(args.passphrase_file).read_text().rstrip("\n")
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\n")
    first = getpass.getpass("Restore key passphrase: ")
    if new and getpass.getpass("Repeat: ") != first:
        raise ValueError("the passphrases do not match")
    return first


def _trusted(settings: Settings, args: argparse.Namespace) -> list[VerifyKey]:
    """The distributor's own key, plus a previous one given with --signer (after a key change)."""
    keys = [load_distributor_keys(settings.DISTRIBUTOR_KEYS_PATH).public().verify_key()]
    if getattr(args, "signer", None):
        keys.append(PublicKeyBundle.model_validate_json(Path(args.signer).read_text()).verify_key())
    return keys


def _backup_folder(settings: Settings, given: Path | None) -> Path:
    folder = given or settings.BACKUP_DIR
    if folder is None:
        raise ValueError("give --out or set DISTRIBUTOR_BACKUP_DIR")
    return Path(folder)


async def _schema_revision(settings: Settings) -> str | None:
    db = open_database(settings)
    try:
        async with db.engine.connect() as conn:
            return await conn.scalar(text("SELECT version_num FROM alembic_version"))
    finally:
        await db.close()


async def _export(settings: Settings, folder: Path, keep_days: int | None) -> Path:
    keys = load_distributor_keys(settings.DISTRIBUTOR_KEYS_PATH)
    facts = ArchiveFacts(
        kind="distributor-database",
        source_id="distributor",
        content="pg_dump-custom",
        schema_revision=await _schema_revision(settings),
        app_version=settings.APP_VERSION,
    )
    return await export_database(
        settings.DATABASE_URL.get_secret_value(),
        folder,
        facts=facts,
        recipients=[load_restore_public(p) for p in settings.BACKUP_RESTORE_KEYS],
        signer=keys.signing_key(),
        pg_dump=settings.pg_tool("pg_dump"),
        now=datetime.now(UTC),
        keep_days=keep_days,
    )


async def _backup(settings: Settings, args: argparse.Namespace) -> None:
    target = await _export(settings, _backup_folder(settings, args.out), settings.BACKUP_KEEP_DAYS)
    print(f"backup written: {target} ({target.stat().st_size} bytes, encrypted and signed)")


async def _backup_key(settings: Settings, args: argparse.Namespace) -> None:
    out = Path(args.out)
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    private, public = out / "restore-key.private.json", out / "restore-key.public.json"
    key = RestoreKey.generate()
    key.save(private, public, _passphrase(args, new=True))
    print(f"restore key {key.fingerprint}")
    print(f"  {public}: copy to the server, list it in DISTRIBUTOR_BACKUP_RESTORE_KEYS")
    print(f"  {private}: keep OFF the server (e.g. two USB drives in a safe), with the passphrase")


async def _backup_verify(settings: Settings, args: argparse.Namespace) -> None:
    info = verify_archive_file(Path(args.file), _trusted(settings, args))
    print(f"{args.file}: signature OK (signed by {info.signer_fingerprint})")
    print(f"  {info.facts.kind} from {info.facts.source_id}, made {info.created_at.isoformat()}")
    size = f"{info.plaintext_bytes} bytes in {info.chunks} chunks"
    print(f"  schema {info.facts.schema_revision}, {size}")
    print("  sealed for restore keys: " + ", ".join(info.recipient_fingerprints))


async def _backup_test(settings: Settings, args: argparse.Namespace) -> None:
    folder = settings.BACKUP_DIR
    archive = Path(args.file) if args.file else (latest_archive(folder) if folder else None)
    if archive is None:
        raise ValueError("give an archive, or set DISTRIBUTOR_BACKUP_DIR to test the newest")
    key = RestoreKey.load(Path(args.restore_key), _passphrase(args, new=False))
    server = settings.RESTORE_TEST_SERVER_URL
    result = await restore_test(
        archive,
        trusted=_trusted(settings, args),
        restore_key=key.private_key,
        database_url=settings.DATABASE_URL.get_secret_value(),
        server_url=server.get_secret_value() if server else None,
        pg_restore=settings.pg_tool("pg_restore"),
        now=datetime.now(UTC),
        state_dir=folder,
    )
    if not result.ok:
        raise BackupError(f"restore test FAILED for {archive.name}: {result.error}")
    counts = ", ".join(f"{n} {t}" for t, n in result.rows.items())
    print(f"restore test passed for {archive.name}: schema {result.schema_revision}; {counts}")


async def _restore(settings: Settings, args: argparse.Namespace) -> None:
    folder = _backup_folder(settings, None)
    key = RestoreKey.load(Path(args.restore_key), _passphrase(args, new=False))
    info, safety = await restore_database(
        Path(args.file),
        trusted=_trusted(settings, args),
        restore_key=key.private_key,
        database_url=settings.DATABASE_URL.get_secret_value(),
        confirm=args.confirm,
        pg_restore=settings.pg_tool("pg_restore"),
        safety_export=lambda: _export(settings, folder, None),
        log_dir=folder,
        actor=getpass.getuser(),
    )
    made = info.created_at.isoformat()
    print(f"restored {args.file} (made {made}, schema {info.facts.schema_revision})")
    print(f"the database as it was before is in {safety}")
    print("next: in apps/distributor run `uv run alembic upgrade head` (does nothing if current),")
    print("      then start distributor-web and distributor-sync")


async def _wave_codes(settings: Settings, args: argparse.Namespace) -> None:
    async def work(session: Any) -> None:
        print(
            "Give each proctor only their lab's code, just before that wave. This view is logged."
        )
        for lab_id, wave, code in await ExamController(session, settings).wave_codes(
            args.exam, ACTOR
        ):
            print(f"{lab_id:<16} wave {wave}: {code}")

    await _with_session(settings, work)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="distributor-admin", description=__doc__)
    sub = parser.add_subparsers(required=True)

    def command(name: str, handler: Callable[..., Awaitable[None]], help_text: str) -> Any:
        p = sub.add_parser(name, help=help_text)
        p.set_defaults(handler=handler)
        return p

    p = command(
        "create-user", _create_user, "add a doctor or admin (password read from the prompt)"
    )
    p.add_argument("--username", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--role", choices=[r.value for r in UserRole], default=UserRole.DOCTOR.value)

    p = command("create-subject", _create_subject, "add a subject with its chapter numbers")
    p.add_argument("--code", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--chapters", required=True, help="e.g. 1,2,3,4")

    p = command("assign-subject", _assign_subject, "let a doctor manage a subject's bank")
    p.add_argument("--code", required=True)
    p.add_argument("--username", required=True)

    p = command("add-lab", _add_lab, "add or update a lab")
    p.add_argument("--id", required=True)
    p.add_argument("--name", default="")
    p.add_argument("--seats", required=True, type=int)

    p = command("enroll-lab", _enroll_lab, "register a master's public keys (in person)")
    p.add_argument("--bundle", required=True, help="the master's public.json")
    p.add_argument("--signing-fingerprint", required=True)
    p.add_argument("--encryption-fingerprint", required=True)

    p = command("revoke-lab", _revoke_lab, "revoke a lab's enrollment (lost or replaced master)")
    p.add_argument("--id", required=True)

    command("list-labs", _list_labs, "list labs and enrollment state")

    p = command("create-exam", _create_exam, "create an exam from an approved recipe")
    p.add_argument("--id", required=True)
    p.add_argument("--subject", required=True)
    p.add_argument("--recipe", required=True, help="the approved recipe's name")
    p.add_argument("--title", required=True)
    p.add_argument("--minutes", required=True, type=int)
    p.add_argument("--from", dest="valid_from", required=True, type=_datetime)
    p.add_argument("--until", dest="valid_until", required=True, type=_datetime)
    p.add_argument("--labs", required=True, help="comma-separated lab IDs")

    p = command(
        "import-roster", _import_roster, "import a lab's roster (.xlsx: student_id, name, wave)"
    )
    p.add_argument("--exam", required=True)
    p.add_argument("--lab", required=True)
    p.add_argument("--file", required=True)

    p = command("build-packages", _build, "build one sealed package per lab")
    p.add_argument("--exam", required=True)

    p = command("publish", _publish, "make built packages available to the masters")
    p.add_argument("--exam", required=True)

    p = command("wave-codes", _wave_codes, "show the wave codes for the coordinator (logged)")
    p.add_argument("--exam", required=True)

    p = command("backup", _backup, "write an encrypted, signed backup archive (nightly)")
    p.add_argument("--out", type=Path, help="folder (default DISTRIBUTOR_BACKUP_DIR)")

    p = command("backup-key", _backup_key, "make a restore key (once; keep it off the server)")
    p.add_argument("action", choices=["create"])
    p.add_argument("--out", required=True, help="folder for the two key files")

    p = command("backup-verify", _backup_verify, "check an archive's signature (no key needed)")
    p.add_argument("file")
    p.add_argument("--signer", help="a previous distributor public.json, after a key change")

    p = command("backup-test", _backup_test, "restore an archive into a throwaway database")
    p.add_argument("file", nargs="?", help="default: the newest in DISTRIBUTOR_BACKUP_DIR")
    p.add_argument("--restore-key", required=True, help="restore-key.private.json")
    p.add_argument("--passphrase-file", help="read the passphrase from this file")
    p.add_argument("--signer", help="a previous distributor public.json, after a key change")

    p = command("restore", _restore, "replace the database from an archive (services stopped)")
    p.add_argument("file")
    p.add_argument("--restore-key", required=True, help="restore-key.private.json")
    p.add_argument("--confirm", required=True, help="the database's name, to confirm")
    p.add_argument("--passphrase-file", help="read the passphrase from this file")
    p.add_argument("--signer", help="a previous distributor public.json, after a key change")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        asyncio.run(args.handler(get_settings(), args))
    except (
        ValueError,
        ExamError,
        LabError,
        KeyFileError,
        ValidationError,
        OSError,
        BackupError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    return 0


if __name__ == "__main__":
    sys.exit(main())
