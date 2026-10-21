"""The master-facing API: the one listener exposed beyond the institute, mutual TLS only.

Kept deliberately small: list this lab's published packages, download one. Every request is
signed with the lab's enrolled key (exam_core.sync_auth) on top of the TLS client certificate.
"""

import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from exam_core.sync_auth import HEADER_NAME
from fastapi import APIRouter, Depends, FastAPI, Request, status
from fastapi.responses import JSONResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from distributor.controllers.sync import SyncController
from distributor.db import open_database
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
}

router = APIRouter(prefix="/api/v1/sync", tags=["Sync"])


async def signed_lab(
    request: Request,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> str:
    body = await request.body()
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
    app.include_router(health.router)
    app.include_router(router)

    @app.exception_handler(SignalError)
    async def _signal(request: Request, exc: SignalError) -> Response:
        if exc.signal in (Signal.SYNC_UNAUTHORIZED, Signal.SYNC_REPLAYED):
            logger.warning("sync.refused", extra={"signal": exc.signal.value, "why": exc.detail})
        return JSONResponse(
            {"signal": exc.signal.value},
            status_code=_STATUS_FOR.get(exc.signal, status.HTTP_400_BAD_REQUEST),
        )

    return app
