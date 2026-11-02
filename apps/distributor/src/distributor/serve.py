"""Entry points: `distributor-web` (doctors' pages) and `distributor-sync` (mTLS master API).

Each runs its app and, when its metrics port is set, a Prometheus listener beside it in the
same process (docs/MONITORING.md).
"""

import asyncio
import contextlib
import signal
import ssl
from collections.abc import Iterator

import uvicorn
from exam_core.logs import configure_logging
from exam_core.tls import mtls_server_context

from distributor.metrics import metrics_app
from distributor.settings import Settings, get_settings
from distributor.sync.app import create_sync_app
from distributor.web.app import create_web_app


class _Server(uvicorn.Server):
    """With two servers in one process each would install SIGINT/SIGTERM handlers and the
    second would replace the first's; _serve handles the signals once, for both."""

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


async def _serve(settings: Settings, app: object, config: dict, metrics_port: int | None) -> None:
    servers = [_Server(uvicorn.Config(app, log_config=None, **config))]
    if metrics_port is not None and settings.METRICS_TOKEN is not None:
        metrics = metrics_app(settings.METRICS_TOKEN.get_secret_value())
        servers.append(
            _Server(
                uvicorn.Config(
                    metrics,
                    host=settings.METRICS_HOST,
                    port=metrics_port,
                    log_config=None,
                    access_log=False,  # Prometheus calls every few seconds
                    lifespan="off",
                )
            )
        )

    def stop() -> None:
        for server in servers:
            server.should_exit = True

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):  # Windows: Ctrl+C still ends the process
            loop.add_signal_handler(sig, stop)
    await asyncio.gather(*(s.serve() for s in servers))


def web() -> None:
    settings = get_settings()
    configure_logging(settings.LOG_FORMAT, "distributor-web")
    config = {
        "host": settings.WEB_HOST,
        "port": settings.WEB_PORT,
        "proxy_headers": False,  # the network allowlist must see the real client address
    }
    asyncio.run(_serve(settings, create_web_app(settings), config, settings.WEB_METRICS_PORT))


def sync_tls_context(settings: Settings) -> ssl.SSLContext:
    paths = (
        settings.SYNC_TLS_CERT,
        settings.SYNC_TLS_KEY,
        settings.SYNC_TLS_CA,
        settings.SYNC_TLS_CRL,
    )
    if any(p is None for p in paths):
        raise SystemExit(
            "set DISTRIBUTOR_SYNC_TLS_CERT, _KEY, _CA and _CRL: the sync API is mTLS only"
        )
    cert, key, ca, crl = paths
    return mtls_server_context(cert=cert, key=key, ca_cert=ca, crl=crl)  # type: ignore[arg-type]


def sync() -> None:
    settings = get_settings()
    configure_logging(settings.LOG_FORMAT, "distributor-sync")
    context = sync_tls_context(settings)  # fail at startup, not on the first connection
    config = {
        "host": settings.SYNC_HOST,
        "port": settings.SYNC_PORT,
        "ssl_context_factory": lambda _config, _default: context,
        "proxy_headers": False,
    }
    asyncio.run(_serve(settings, create_sync_app(settings), config, settings.SYNC_METRICS_PORT))
