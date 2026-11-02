"""`lab-master-admin`: lab IT's commands on the master itself.

Proctor accounts normally come from the distributor (the coordinator's People page). When a
master's link isn't working yet, lab IT can make a local emergency account here; it is never
removed by a sync, so remove it when it's no longer needed.

    lab-master-admin proctor add --username it.lab2305 --name "Lab IT"   (asks for the password)
    lab-master-admin proctor list
    lab-master-admin proctor remove --username it.lab2305

Backups (docs/BACKUPS.md):

    lab-master-admin backup copy                     a checked local copy, like "Back up now"
    lab-master-admin backup export                   an encrypted, signed archive to take away
    lab-master-admin backup verify FILE              check an archive's signature
    lab-master-admin backup test FILE --restore-key KEY
    lab-master-admin backup restore FILE [--restore-key KEY] --confirm LAB_ID   (master stopped)

After the distributor was restored from an older backup, send the results it lost again:

    lab-master-admin results resend --since 2026-11-02T03:00+02:00
"""

import argparse
import asyncio
import getpass
import sys
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

from exam_core.archive import ArchiveError, RestoreKey, load_restore_public
from exam_core.keys import PublicKeyBundle
from nacl.signing import VerifyKey

from master.controllers.backup import (
    BackupError,
    backup_database,
    check_archive,
    export_archive,
    restore_database,
    verify_archive_file,
)
from master.controllers.proctors import MIN_PASSWORD_LENGTH, ProctorService
from master.enums import EventKind
from master.lock import LockHeld, exclusive
from master.models.repositories import EventRepo, OutboxRepo
from master.runtime import StartupError, load_master_keys
from master.serve import build_runtime
from master.settings import Settings, get_settings


def _password() -> str:
    first = getpass.getpass(f"Password (at least {MIN_PASSWORD_LENGTH} characters): ")
    if getpass.getpass("The same password again: ") != first:
        raise SystemExit("The two passwords differ; nothing was changed.")
    return first


async def _run(args: argparse.Namespace) -> int:
    runtime = await build_runtime(get_settings())
    proctors = ProctorService(runtime)
    try:
        if args.action == "add":
            password = sys.stdin.readline().rstrip("\n") if args.password_stdin else _password()
            await proctors.add_local(args.username, args.name, password)
            print(f"Local proctor {args.username} saved. Remove it when it's no longer needed.")
        elif args.action == "remove":
            removed = await proctors.remove_local(args.username)
            print("Removed." if removed else "No local proctor with that username.")
            return 0 if removed else 1
        else:
            for p in await proctors.list():
                print(f"{p.username:24s} {p.source.value:12s} {p.display_name}")
    except ValueError as exc:
        print(f"Not saved: {exc}", file=sys.stderr)
        return 2
    finally:
        await runtime.db.close()
    return 0


def _passphrase(args: argparse.Namespace) -> str:
    if args.passphrase_file:
        return Path(args.passphrase_file).read_text().rstrip("\n")
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\n")
    return getpass.getpass("Restore key passphrase: ")


def _trusted(settings: Settings, args: argparse.Namespace) -> list[VerifyKey]:
    """This master's own key, plus its previous one given with --signer (a re-keyed master)."""
    keys = [load_master_keys(settings.KEYS_PATH, settings.LAB_ID).public().verify_key()]
    if getattr(args, "signer", None):
        keys.append(PublicKeyBundle.model_validate_json(Path(args.signer).read_text()).verify_key())
    return keys


async def _backup(args: argparse.Namespace) -> int:
    settings = get_settings()
    now = datetime.now(UTC)
    if args.action == "copy":
        path = await backup_database(settings.sqlite_path, settings.backup_dir, now)
        print(f"Checked copy written: {path}")
    elif args.action == "export":
        keys = load_master_keys(settings.KEYS_PATH, settings.LAB_ID)
        path = export_archive(
            settings.sqlite_path,
            Path(args.out) if args.out else settings.backup_dir,
            lab_id=settings.LAB_ID,
            app_version=version("master"),
            recipients=[load_restore_public(p) for p in settings.BACKUP_RESTORE_KEYS],
            signer=keys.signing_key(),
            now=now,
        )
        print(f"Archive written (encrypted and signed): {path}")
    elif args.action == "verify":
        info = verify_archive_file(Path(args.file), _trusted(settings, args))
        print(
            f"Signature OK: {info.facts.kind} from {info.facts.source_id}, made {info.created_at}"
        )
    elif args.action == "test":
        key = RestoreKey.load(Path(args.restore_key), _passphrase(args))
        info, facts = check_archive(
            Path(args.file),
            trusted=_trusted(settings, args),
            restore_key=key.private_key,
            lab_id=settings.LAB_ID,
            scratch=settings.backup_dir,
        )
        counts = ", ".join(f"{n} {t}" for t, n in facts.rows.items())
        print(f"Restore test passed: schema {facts.schema_revision}; {counts}")
    else:
        source = Path(args.file)
        key = (
            RestoreKey.load(Path(args.restore_key), _passphrase(args)) if args.restore_key else None
        )
        with exclusive(settings.DATA_DIR):  # refuses while the master runs
            safety = restore_database(
                source,
                db_path=settings.sqlite_path,
                backup_dir=settings.backup_dir,
                lab_id=settings.LAB_ID,
                confirm=args.confirm,
                trusted=_trusted(settings, args) if source.suffix == ".mbk" else [],
                restore_key=key.private_key if key else None,
                now=now,
                actor=getpass.getuser(),
            )
        print(f"Restored from {source.name}.")
        if safety:
            print(f"The database as it was before is in {safety}")
        print("Next: start the master; the proctor re-enters the code of any wave that was open.")
    return 0


async def _resend(args: argparse.Namespace) -> int:
    since = datetime.fromisoformat(args.since)
    if since.tzinfo is None:
        raise BackupError("give --since with a time zone, e.g. 2026-11-02T03:00+02:00")
    runtime = await build_runtime(get_settings())
    try:
        now = runtime.clock.now()
        async with runtime.db.writer() as session, session.begin():
            count = await OutboxRepo(session).mark_for_resend(since, now)
            await EventRepo(session).record(now, EventKind.RESULTS_RESEND, count=count)
    finally:
        await runtime.db.close()
    print(
        f"{count} sealed results will be sent again on the next sync (the master must be running)."
    )
    return 0


async def _guarded(args: argparse.Namespace) -> int:
    try:
        if args.group == "backup":
            return await _backup(args)
        return await (_resend(args) if args.group == "results" else _run(args))
    except (BackupError, ArchiveError, LockHeld, StartupError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def main() -> None:
    parser = argparse.ArgumentParser(prog="lab-master-admin", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="group", required=True)
    proctor = sub.add_parser("proctor", help="proctor accounts on this master")
    actions = proctor.add_subparsers(dest="action", required=True)
    add = actions.add_parser("add", help="add or update a local emergency account")
    add.add_argument("--username", required=True)
    add.add_argument("--name", default="")
    add.add_argument(
        "--password-stdin", action="store_true", help="read the password from standard input"
    )
    remove = actions.add_parser("remove", help="remove a local account")
    remove.add_argument("--username", required=True)
    actions.add_parser("list", help="every account that can sign in here")

    backup = sub.add_parser("backup", help="checked copies, archives, restore tests, restores")
    steps = backup.add_subparsers(dest="action", required=True)
    steps.add_parser("copy", help="a checked local copy in the backup folder")
    export = steps.add_parser("export", help="an encrypted, signed archive to take away")
    export.add_argument("--out", help="folder (default: the backup folder)")
    verify = steps.add_parser("verify", help="check an archive's signature (no key needed)")
    verify.add_argument("file")
    verify.add_argument("--signer", help="this master's previous public.json (re-keyed)")
    test = steps.add_parser("test", help="decrypt into a scratch file and check it")
    test.add_argument("file")
    test.add_argument("--restore-key", required=True)
    test.add_argument("--passphrase-file")
    test.add_argument("--signer", help="this master's previous public.json (re-keyed)")
    restore = steps.add_parser("restore", help="replace the database (stop the master first)")
    restore.add_argument("file", help="an archive (.mbk) or a local copy (.db)")
    restore.add_argument("--restore-key", help="needed for an archive")
    restore.add_argument("--passphrase-file")
    restore.add_argument("--confirm", required=True, help="this master's lab ID, to confirm")
    restore.add_argument("--signer", help="this master's previous public.json (re-keyed)")
    results = sub.add_parser(
        "results", help="sealed results waiting for or sent to the distributor"
    )
    steps = results.add_subparsers(dest="action", required=True)
    resend = steps.add_parser("resend", help="send acknowledged results again (dist. restored)")
    resend.add_argument("--since", required=True, help="sealed since, e.g. 2026-11-02T03:00+02:00")
    raise SystemExit(asyncio.run(_guarded(parser.parse_args())))
