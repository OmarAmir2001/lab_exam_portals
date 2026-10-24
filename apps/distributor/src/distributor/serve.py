"""Entry points: `distributor-web` (doctors' pages) and `distributor-sync` (mTLS master API)."""

import ssl

import uvicorn
from exam_core.tls import mtls_server_context

from distributor.settings import Settings, get_settings
from distributor.sync.app import create_sync_app
from distributor.web.app import create_web_app


def web() -> None:
    settings = get_settings()
    uvicorn.run(
        create_web_app(settings),
        host=settings.WEB_HOST,
        port=settings.WEB_PORT,
        proxy_headers=False,  # the network allowlist must see the real client address
    )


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
    context = sync_tls_context(settings)  # fail at startup, not on the first connection
    uvicorn.run(
        create_sync_app(settings),
        host=settings.SYNC_HOST,
        port=settings.SYNC_PORT,
        ssl_context_factory=lambda _config, _default: context,
        proxy_headers=False,
    )
