"""`lab-master`: one process, two listeners (portal + admin; a third for metrics when
MASTER_METRICS_PORT is set), the ticker and the sync worker.

The master runs as a single process by design (SQLite, in-memory pools, one clock).
"""

import asyncio
import contextlib
import logging
import signal
import ssl
from collections.abc import Iterator
from datetime import timedelta

import uvicorn
from exam_core.logs import configure_logging

from master.controllers.backup import AutoBackup
from master.controllers.clock import ClockKeeper, start_clock
from master.controllers.exam import ExamService
from master.controllers.ops import master_ops
from master.controllers.pcs import PcService
from master.controllers.sync import DistributorClient, SyncWorker
from master.db import open_database
from master.lab_config import LabPcs
from master.lock import LockHeld, exclusive
from master.metrics import MASTER, metrics_app
from master.runtime import Runtime, load_distributor_key, load_master_keys
from master.settings import Settings, get_settings
from master.web.admin_app import create_admin_app
from master.web.portal_app import create_portal_app

logger = logging.getLogger("master")


async def build_runtime(settings: Settings) -> Runtime:
    """Everything that must be right before the first student arrives fails here, loudly."""
    lab = LabPcs(settings.LAB_ID, tuple(settings.PC_NETWORKS))
    keys = load_master_keys(settings.KEYS_PATH, settings.LAB_ID)
    distributor_key = load_distributor_key(settings.DISTRIBUTOR_PUBLIC_KEY_PATH)
    db = open_database(settings.sqlite_path)
    clock = await start_clock(db, timedelta(seconds=settings.TICK_SECONDS))
    runtime = Runtime(
        settings=settings, db=db, lab=lab, clock=clock, keys=keys, distributor_key=distributor_key
    )
    await PcService(runtime).load()  # the lab's PCs (imports an old lab.yaml the first time)
    if not runtime.lab.pcs and not settings.PC_NETWORKS:
        logger.warning(
            "pcs.none: no PCs and no MASTER_PC_NETWORKS: no PC can use the kiosk. Set the lab's "
            "network(s) and approve PCs on the proctor screen (Lab PCs)."
        )
    return runtime


async def ticker(runtime: Runtime, stop: asyncio.Event) -> None:
    """Persist the clock floor, log clock jumps, lock sessions whose time is up."""
    keeper = ClockKeeper(
        runtime.db, runtime.clock, timedelta(seconds=runtime.settings.CLOCK_JUMP_WARN_SECONDS)
    )
    exam = ExamService(runtime)
    settings = runtime.settings
    backups = AutoBackup(
        settings.sqlite_path,
        settings.backup_dir,
        every=timedelta(minutes=settings.BACKUP_EVERY_MINUTES),
        keep=settings.BACKUP_KEEP,
    )
    while not stop.is_set():
        try:
            await keeper.tick()
            await exam.sweep_timeouts()
            await backups.tick(running=await exam.wave_running(), now=runtime.clock.now())
        except Exception:  # the ticker must outlive any single failure
            logger.exception("ticker.error")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=runtime.settings.TICK_SECONDS)


def _tls(settings: Settings) -> ssl.SSLContext | None:
    if settings.TLS_CERT is None or settings.TLS_KEY is None:
        logger.warning("tls.disabled: lab-side listeners use plain HTTP (development only)")
        return None
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2  # kiosk browsers on older lab PCs
    context.load_cert_chain(settings.TLS_CERT, settings.TLS_KEY)
    return context


class _Server(uvicorn.Server):
    """uvicorn installs its own SIGINT/SIGTERM handlers per server; with two servers in one
    process the second replaces the first's. The master handles signals once, for both."""

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


def _server(app: object, host: str, port: int, tls: ssl.SSLContext | None) -> uvicorn.Server:
    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        proxy_headers=False,
        log_config=None,  # keep configure_logging's handlers
        ssl_context_factory=(lambda _c, _d: tls) if tls else None,
    )
    return _Server(config)


async def metrics_loop(runtime: Runtime, stop: asyncio.Event) -> None:
    """Refresh the database counts the metrics listener publishes."""
    MASTER.runtime = runtime
    while not stop.is_set():
        try:
            MASTER.ops = await master_ops(runtime)
        except Exception:  # monitoring must never disturb an exam; the next pass retries
            logger.exception("metrics.refresh_failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=runtime.settings.METRICS_REFRESH_SECONDS)


async def run(settings: Settings) -> None:
    runtime = await build_runtime(settings)
    stop = asyncio.Event()
    tls = _tls(settings)
    portal = _server(create_portal_app(runtime), settings.PORTAL_HOST, settings.PORTAL_PORT, tls)
    admin_app = create_admin_app(runtime)
    admin = _server(admin_app, settings.ADMIN_HOST, settings.ADMIN_PORT, tls)
    servers = [portal, admin]
    tasks = [asyncio.create_task(ticker(runtime, stop), name="ticker")]
    if settings.METRICS_PORT is not None and settings.METRICS_TOKEN is not None:
        metrics = metrics_app(settings.METRICS_TOKEN.get_secret_value())
        servers.append(
            _Server(
                uvicorn.Config(
                    metrics,
                    host=settings.METRICS_HOST,
                    port=settings.METRICS_PORT,
                    log_config=None,
                    access_log=False,
                    lifespan="off",
                )
            )
        )
        tasks.append(asyncio.create_task(metrics_loop(runtime, stop), name="metrics"))
    client = None
    if settings.sync_enabled:
        client = DistributorClient(runtime)
        worker = SyncWorker(runtime, client)
        sync_now = asyncio.Event()
        admin_app.state.sync_now = sync_now

        async def sync_loop() -> None:
            await worker.run_forever(stop, wake=sync_now)

        tasks.append(asyncio.create_task(sync_loop(), name="sync"))

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)

    async def stopper() -> None:
        await stop.wait()
        for server in servers:
            server.should_exit = True

    tasks.append(asyncio.create_task(stopper(), name="stopper"))
    try:
        await asyncio.gather(*(server.serve() for server in servers))
    finally:
        stop.set()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if client is not None:
            await client.close()
        await runtime.db.close()


def main() -> None:
    settings = get_settings()
    configure_logging(settings.LOG_FORMAT, f"lab-master:{settings.LAB_ID}")
    try:
        with exclusive(settings.DATA_DIR):  # one master per data folder; no restore under it
            asyncio.run(run(settings))
    except LockHeld as exc:
        raise SystemExit(f"not started: {exc}") from exc
