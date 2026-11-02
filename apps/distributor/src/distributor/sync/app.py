"""The master-facing API: the one listener exposed beyond the institute, mutual TLS only.

Kept deliberately small: list this lab's published packages, download one. Every request is
signed with the lab's enrolled key (exam_core.sync_auth) on top of the TLS client certificate.
"""

import base64
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from exam_core.sync_auth import HEADER_NAME
from fastapi import APIRouter, Depends, FastAPI, Request, status
from fastapi.responses import JSONResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from distributor.controllers.results import ResultsController
from distributor.controllers.sync import SyncController
from distributor.db import open_database
from distributor.keys import load_distributor_keys
from distributor.metrics import HttpMetrics
from distributor.settings import Settings
from distributor.signals import Signal, SignalError
from distributor.web import health
from distributor.web.deps import get_session, get_settings

logger = logging.getLogger("distributor.sync")

_STATUS_FOR = {
    Signal.SYNC_UNAUTHORIZED: status.HTTP_401_UNAUTHORIZED,
    Signal.SYNC_REPLAYED: status.HTTP_401_UNAUTHORIZED,
    Signal.SYNC_RATE_LIMITED: status.HTTP_429_TOO_MANY_REQUESTS,
    Signal.NOT_FOUND: status.HTTP_404_NOT_FOUND,
    Signal.RESULTS_TOO_LARGE: status.HTTP_413_CONTENT_TOO_LARGE,
    Signal.RESULTS_REJECTED: status.HTTP_422_UNPROCESSABLE_CONTENT,
    Signal.RESULTS_CONFLICT: status.HTTP_409_CONFLICT,
    Signal.NOT_READY: status.HTTP_503_SERVICE_UNAVAILABLE,
}

router = APIRouter(prefix="/api/v1/sync", tags=["Sync"])


async def _limited_body(request: Request, max_bytes: int) -> bytes:
    """Never read more than the limit, whatever Content-Length claims."""
    claimed = request.headers.get("content-length")
    if claimed is not None and (not claimed.isdigit() or int(claimed) > max_bytes):
        raise SignalError(Signal.RESULTS_TOO_LARGE)
    chunks, total = [], 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise SignalError(Signal.RESULTS_TOO_LARGE)
        chunks.append(chunk)
    return b"".join(chunks)


async def signed_lab(
    request: Request,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> str:
    body = await _limited_body(request, settings.RESULTS_MAX_BYTES)
    request.state.body = body
    return await SyncController(session, settings).authenticate(
        request.headers.get(HEADER_NAME, ""),
        method=request.method,
        path=request.url.path,
        body=body,
        now=datetime.now(UTC),
    )


@router.get("/packages")
async def list_packages(
    lab_id: str = Depends(signed_lab),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, object]:
    packages = await SyncController(session, settings).list_packages(lab_id, datetime.now(UTC))
    return {
        "lab_id": lab_id,
        "packages": [
            {
                "package_id": p.package_id,
                "exam_id": p.exam_id,
                "sha256": p.sha256,
                "size": p.size,
                "valid_until": p.valid_until.isoformat(),
            }
            for p in packages
        ],
    }


@router.get("/packages/{package_id}")
async def download_package(
    package_id: str,
    lab_id: str = Depends(signed_lab),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    if len(package_id) != 32 or any(c not in "0123456789abcdef" for c in package_id):
        raise SignalError(Signal.NOT_FOUND)
    data = await SyncController(session, settings).download(lab_id, package_id)
    return Response(data, media_type="application/octet-stream")


@router.post("/results")
async def receive_results(
    request: Request,
    lab_id: str = Depends(signed_lab),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, str]:
    keys = request.app.state.distributor_keys
    if keys is None:
        raise SignalError(Signal.NOT_READY)
    receipt = await ResultsController(session, settings, keys).receive(lab_id, request.state.body)
    return {"signal": Signal.OK.value, "receipt": base64.b64encode(receipt).decode("ascii")}


PROCTORS_FORMAT_VERSION = 1


@router.get("/proctors")
async def proctors(
    lab_id: str = Depends(signed_lab),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, object]:
    """Who may sign in on this lab's proctor screen: usernames, names and password hashes
    (Argon2id) only, never passwords. Over mutual TLS, to the lab's enrolled master only."""
    rows = await SyncController(session, settings).proctors(lab_id)
    return {
        "format_version": PROCTORS_FORMAT_VERSION,
        "lab_id": lab_id,
        "proctors": [
            {
                "username": u.username,
                "display_name": u.display_name,
                "password_hash": u.password_hash,
            }
            for u in rows
        ],
    }


@router.post("/lab-status")
async def lab_status(
    request: Request,
    lab_id: str = Depends(signed_lab),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, str]:
    """The master's PC counts (in use, out of service, waiting): waves are planned on them."""
    await SyncController(session, settings).record_lab_status(
        lab_id, request.state.body, datetime.now(UTC)
    )
    return {"signal": Signal.OK.value}


def create_sync_app(settings: Settings) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if getattr(app.state, "db", None) is None:
            app.state.db = open_database(settings)
        yield
        await app.state.db.close()

    app = FastAPI(
        title=f"{settings.APP_NAME} sync",
        version=settings.APP_VERSION,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings
    app.state.db = None
    # Needed to open results and sign receipts; a bad path fails at startup, not mid-exam.
    app.state.distributor_keys = (
        load_distributor_keys(settings.DISTRIBUTOR_KEYS_PATH)
        if settings.DISTRIBUTOR_KEYS_PATH is not None
        else None
    )
    app.add_middleware(HttpMetrics)
    app.include_router(health.router)
    app.include_router(router)

    @app.exception_handler(SignalError)
    async def _signal(request: Request, exc: SignalError) -> Response:
        if exc.signal in (Signal.SYNC_UNAUTHORIZED, Signal.SYNC_REPLAYED):
            logger.warning(
                "sync.refused: %s (%s) from %s",
                exc.signal.value,
                exc.detail or "no detail",
                request.client.host if request.client else "?",
            )
        return JSONResponse(
            {"signal": exc.signal.value},
            status_code=_STATUS_FOR.get(exc.signal, status.HTTP_400_BAD_REQUEST),
        )

    return app
