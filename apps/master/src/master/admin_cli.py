"""`lab-master-admin`: lab IT's commands on the master itself.

Proctor accounts normally come from the distributor (the coordinator's People page). When a
master's link isn't working yet, lab IT can make a local emergency account here; it is never
removed by a sync, so remove it when it's no longer needed.

    lab-master-admin proctor add --username it.lab2305 --name "Lab IT"   (asks for the password)
    lab-master-admin proctor list
    lab-master-admin proctor remove --username it.lab2305
"""

import argparse
import asyncio
import getpass
import sys

from master.controllers.proctors import MIN_PASSWORD_LENGTH, ProctorService
from master.serve import build_runtime
from master.settings import get_settings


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
    raise SystemExit(asyncio.run(_run(parser.parse_args())))
