"""Start the whole local demo with one command, and stop it all with Ctrl+C.

    uv run python scripts/demo_up.py            # start (first run also builds the demo)
    uv run python scripts/demo_up.py --build    # rebuild the front end first (after pulling code)

What it does, in order (each step is safe to repeat):
  1. starts the demo PostgreSQL container (data persists between runs);
  2. builds the demo (keys, accounts, exams) if it doesn't exist yet;
  3. builds the front end if it isn't built (or with --build);
  4. applies database migrations for the distributor and every lab master;
  5. starts distributor-sync, distributor-web and one lab master per demo lab, plus a kiosk relay
     per seat (the master knows a PC only by its address; a relay connects from the seat's one);
  6. prints where everything is, and waits. Ctrl+C (or closing the terminal) stops every app;
     the database keeps running.

If a demo was left running (its terminal killed outright, for instance):
    uv run python scripts/demo_up.py --stop

Logs go to var/dev/logs/. Local demo only: never use this to run a real exam.
"""

import argparse
import asyncio
import contextlib
import ctypes
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DEV = ROOT / "var" / "dev"
LOGS = DEV / "logs"
DISTRIBUTOR = ROOT / "apps" / "distributor"
MASTER = ROOT / "apps" / "master"
COMPOSE = ["docker", "compose", "-f", str(ROOT / "docker" / "compose.dev.yml")]
BUILT_MARKERS = (
    DISTRIBUTOR / "src/distributor/web/static/build/momtahan.css",
    MASTER / "src/master/web/static/build/momtahan.css",
    MASTER / "src/master/web/kiosk/index.html",
)
WEB_PORT, SYNC_PORT = 8000, 8443
RELAY_BASE = 28000  # lab-101 seat 1 -> 28011, lab-102 seat 2 -> 28022 ...
STOP_GRACE_SECONDS = 10

sys.path.insert(0, str(ROOT / "scripts"))
from demo_kiosk import relay  # noqa: E402 - the script folder isn't a package
from demo_setup import PASSWORD as DEMO_PASSWORD  # noqa: E402 - one place for the demo password


@dataclass
class Lab:
    lab_id: str
    env: dict[str, str]
    seats: dict[int, str]

    @property
    def portal_port(self) -> int:
        return int(self.env["MASTER_PORTAL_PORT"])

    @property
    def admin_port(self) -> int:
        return int(self.env["MASTER_ADMIN_PORT"])

    def relay_port(self, seat: int) -> int:
        return RELAY_BASE + int(self.lab_id.rsplit("-", 1)[-1][-2:]) * 10 + seat


def say(text: str) -> None:
    print(f"\033[1m==>\033[0m {text}", flush=True)


def fail(text: str) -> None:
    print(f"\n\033[31mStopped:\033[0m {text}", file=sys.stderr)
    sys.exit(1)


def run(cmd: list[str], cwd: Path = ROOT, env: dict[str, str] | None = None) -> None:
    result = subprocess.run(  # noqa: S603 - fixed commands from this script
        cmd, cwd=cwd, env={**os.environ, **(env or {})}, check=False
    )
    if result.returncode != 0:
        fail(f"`{' '.join(cmd)}` failed (exit {result.returncode}); see the output above")


def read_env_file(path: Path) -> dict[str, str]:
    """KEY="value" lines as written by demo_setup.py (comments and blanks skipped)."""
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def labs() -> list[Lab]:
    found = []
    for folder in sorted((DEV / "labs").iterdir()):
        env_file, config = folder / "master.env", folder / "lab.yaml"
        if env_file.is_file() and config.is_file():
            seats = yaml.safe_load(config.read_text(encoding="utf-8"))["seats"]
            found.append(
                Lab(folder.name, read_env_file(env_file), {int(k): v for k, v in seats.items()})
            )
    return found


def port_in_use(port: int) -> bool:
    with socket.socket() as sock:
        return sock.connect_ex(("127.0.0.1", port)) == 0


def wait_for(url: str, seconds: int = 60) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        with (
            contextlib.suppress(OSError),
            urllib.request.urlopen(url, timeout=2) as response,  # noqa: S310 - local URL
        ):
            if response.status == 200:
                return True
        time.sleep(1)
    return False


def prepare(build: bool) -> list[Lab]:
    for tool in ("docker", "uv"):
        if shutil.which(tool) is None:
            fail(f"`{tool}` is not installed (see notes/RUNBOOK.md, section 0)")

    say("Starting the demo database")
    run([*COMPOSE, "up", "-d", "--wait"])

    if not (DEV / "labs").is_dir():
        say("Building the demo for the first time (about a minute)")
        run(["uv", "run", "python", "scripts/demo_setup.py"])

    if build or not all(marker.is_file() for marker in BUILT_MARKERS):
        if shutil.which("npm") is None:
            fail(
                "the front end isn't built and `npm` isn't installed (Node.js 22+, RUNBOOK section 0)"
            )
        if build or not (ROOT / "node_modules").is_dir():
            say("Installing front-end tools (npm ci)")
            run(["npm", "ci"])
        say("Building the front end (styles, fonts, icons, kiosk)")
        run(["npm", "run", "build"])

    found = labs()
    say("Applying database migrations")
    run(["uv", "run", "alembic", "upgrade", "head"], cwd=DISTRIBUTOR)
    for lab in found:
        run(["uv", "run", "alembic", "upgrade", "head"], cwd=MASTER, env=lab.env)
    say("Making sure each proctor screen has the demo proctor (proctor / the demo password)")
    for lab in found:
        result = subprocess.run(  # noqa: S603 - our own command, password on stdin
            [
                str(BIN / "lab-master-admin"),
                "proctor",
                "add",
                "--username",
                "proctor",
                "--name",
                "Demo proctor",
                "--password-stdin",
            ],
            cwd=MASTER,
            env={**os.environ, **lab.env},
            input=DEMO_PASSWORD + "\n",
            text=True,
            capture_output=True,
            check=False,
        )
        if result.returncode != 0:
            fail(f"could not add the demo proctor for {lab.lab_id}: {result.stderr.strip()}")
    return found


PIDFILE = LOGS / "demo.pids"
OUR_PROGRAMS = ("demo_up.py", "distributor-sync", "distributor-web", "lab-master")


def _argv(pid: int) -> list[str]:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return []
    return [part.decode(errors="replace") for part in raw.split(b"\0") if part]


def _ours(pid: int) -> bool:
    """Only a Python interpreter running one of this repo's demo programs (never a shell that
    merely mentions one, nor `--stop` itself)."""
    argv = _argv(pid)
    if not argv or not Path(argv[0]).name.startswith("python") or "--stop" in argv:
        return False
    command = " ".join(argv)
    return str(ROOT) in command and any(Path(arg).name in OUR_PROGRAMS for arg in argv[1:3])


def leftover_pids() -> list[int]:
    """Demo processes still running: from the pid file, plus a scan for this repo's programs
    (a launcher killed outright leaves its apps running)."""
    found = set()
    with contextlib.suppress(OSError, ValueError):
        recorded = json.loads(PIDFILE.read_text())
        found |= {
            int(p) for p in [recorded.get("launcher"), *recorded.get("apps", {}).values()] if p
        }
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            found.add(int(entry.name))
    me = os.getpid()
    return sorted(p for p in found if p != me and _ours(p))


def stop_leftovers() -> None:
    pids = leftover_pids()
    if not pids:
        say("Nothing to stop: no demo process is running")
        PIDFILE.unlink(missing_ok=True)
        return
    say(f"Stopping {len(pids)} demo process(es)")
    for sig, wait in (
        (signal.SIGINT, STOP_GRACE_SECONDS),
        (signal.SIGTERM, 5),
        (signal.SIGKILL, 2),
    ):
        for pid in pids:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, sig)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline and any(_ours(p) for p in pids):
            time.sleep(0.5)
        pids = [p for p in pids if _ours(p)]
        if not pids:
            break
    PIDFILE.unlink(missing_ok=True)
    say("Stopped." if not pids else f"Could not stop: {pids}")


def check_ports(found: list[Lab]) -> None:
    ports = [WEB_PORT, SYNC_PORT]
    for lab in found:
        ports += [lab.portal_port, lab.admin_port, *(lab.relay_port(s) for s in lab.seats)]
    busy = [p for p in ports if port_in_use(p)]
    if busy:
        fail(
            f"ports already in use: {', '.join(map(str, busy))}. The demo is probably still "
            "running (another terminal, or left over after its terminal was closed). Stop it "
            "with: uv run python scripts/demo_up.py --stop"
        )


BIN = Path(sys.executable).parent  # this venv's scripts: no `uv run` layer in between
PR_SET_PDEATHSIG = 1


def _die_with_launcher() -> None:
    """In the child, before it starts (Linux): if the launcher dies, however it dies (even
    killed outright, e.g. its terminal force-closed), the kernel stops this app too."""
    with contextlib.suppress(OSError, AttributeError):
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(PR_SET_PDEATHSIG, signal.SIGTERM)


def start(
    name: str, program: str, cwd: Path, env: dict[str, str] | None = None
) -> subprocess.Popen:
    LOGS.mkdir(parents=True, exist_ok=True)
    log = (LOGS / f"{name}.log").open("ab")
    return subprocess.Popen(  # noqa: S603 - fixed commands
        [str(BIN / program)],
        cwd=cwd,
        env={**os.environ, **(env or {})},
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,  # Ctrl+C reaches only this launcher; it stops them in order
        preexec_fn=_die_with_launcher if sys.platform == "linux" else None,
    )


def stop(processes: dict[str, subprocess.Popen]) -> None:
    say("Stopping the apps")
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # a second Ctrl+C mustn't leave apps behind
    for process in processes.values():
        if process.poll() is None:
            process.send_signal(signal.SIGINT)
    deadline = time.monotonic() + STOP_GRACE_SECONDS
    for name, process in processes.items():
        try:
            process.wait(timeout=max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            print(f"   {name} did not stop in time; killing it")
            process.kill()
    PIDFILE.unlink(missing_ok=True)


def banner(found: list[Lab]) -> None:
    access = ROOT / "notes" / "DEMO_ACCESS.md"
    lines = [
        "",
        "\033[1mMomtahan demo is running\033[0m  (Ctrl+C to stop; logs in var/dev/logs/)",
        "",
        f"  Doctors and coordinator   http://localhost:{WEB_PORT}      (dr.amal, coordinator, ...)",
    ]
    for lab in found:
        lines.append(f"  {lab.lab_id} proctor screen   http://localhost:{lab.admin_port}")
        for seat, address in lab.seats.items():
            lines.append(
                f"    seat {seat} kiosk ({address})  http://localhost:{lab.relay_port(seat)}"
            )
    lines += [
        "",
        f"  Passwords and today's wave codes: {access.relative_to(ROOT)}",
        "  Walkthrough: notes/RUNBOOK.md, sections 3-5",
        "",
    ]
    print("\n".join(lines), flush=True)


async def serve(found: list[Lab], processes: dict[str, subprocess.Popen]) -> None:
    relays = [
        asyncio.create_task(relay(lab.relay_port(seat), "127.0.0.1", lab.portal_port, address))
        for lab in found
        for seat, address in lab.seats.items()
    ]
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):  # SIGHUP: the terminal closed
        loop.add_signal_handler(sig, stop_event.set)
    while not stop_event.is_set():
        for name, process in processes.items():
            if process.poll() is not None:
                print(f"\n\033[31m{name} stopped unexpectedly\033[0m: see var/dev/logs/{name}.log")
                stop_event.set()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop_event.wait(), timeout=2)
    for task in relays:
        task.cancel()
    await asyncio.gather(*relays, return_exceptions=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--build", action="store_true", help="rebuild the front end first")
    parser.add_argument(
        "--stop", action="store_true", help="stop a demo that is still running, and exit"
    )
    args = parser.parse_args()
    if args.stop:
        stop_leftovers()
        return

    def interrupted(*_: object) -> None:  # closing the terminal counts as Ctrl+C
        raise KeyboardInterrupt

    signal.signal(signal.SIGHUP, interrupted)
    signal.signal(signal.SIGTERM, interrupted)

    found = prepare(args.build)
    if not found:
        fail("no demo labs found in var/dev/labs (run scripts/demo_setup.py)")
    check_ports(found)

    say("Starting the apps")
    processes = {
        "distributor-sync": start("distributor-sync", "distributor-sync", DISTRIBUTOR),
        "distributor-web": start("distributor-web", "distributor-web", DISTRIBUTOR),
    }
    for lab in found:
        processes[f"master-{lab.lab_id}"] = start(
            f"master-{lab.lab_id}", "lab-master", MASTER, env=lab.env
        )
    PIDFILE.write_text(
        json.dumps(
            {"launcher": os.getpid(), "apps": {name: p.pid for name, p in processes.items()}}
        )
    )
    try:
        checks = [f"http://127.0.0.1:{WEB_PORT}/api/v1/ready"]
        checks += [f"http://127.0.0.1:{lab.admin_port}/api/v1/health" for lab in found]
        for url in checks:
            if not wait_for(url):
                stop(processes)
                fail(f"{url} did not answer within a minute; see var/dev/logs/")
        banner(found)
        asyncio.run(serve(found, processes))
    except KeyboardInterrupt:
        pass
    finally:
        stop(processes)
    say(
        "Stopped. The demo database is still running (data kept); "
        "`docker compose -f docker/compose.dev.yml stop` stops it."
    )


if __name__ == "__main__":
    main()
