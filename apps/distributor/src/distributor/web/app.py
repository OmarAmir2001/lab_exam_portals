"""The doctors' web app (Jinja2 + HTMX). Restricted to the institute network by settings."""

import asyncio
import dataclasses
import ipaddress
import logging
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, Request, status
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

from distributor.backup import backup_status
from distributor.controllers.ops import ops_snapshot
from distributor.controllers.retention import run_auto_purge
from distributor.db import open_database
from distributor.metrics import OPS, HttpMetrics
from distributor.security import Passwords
from distributor.settings import Settings
from distributor.signals import Signal, SignalError
from distributor.web import (
    health,
    routes_admin,
    routes_auth,
    routes_engine,
    routes_recipes,
    routes_results,
    routes_subjects,
)
from distributor.web.cookies import set_sign_in
from distributor.web.deps import LoginRequired, PasswordConfirmRequired
from distributor.web.messages import message
from distributor.web.templating import STATIC_DIR, templates

logger = logging.getLogger("distributor.web")

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
)
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

_STATUS_FOR = {
    Signal.NOT_FOUND: status.HTTP_404_NOT_FOUND,
    Signal.CSRF_FAILED: status.HTTP_403_FORBIDDEN,
    Signal.TOO_MANY_ATTEMPTS: status.HTTP_429_TOO_MANY_REQUESTS,
    Signal.UPLOAD_TOO_LARGE: status.HTTP_413_CONTENT_TOO_LARGE,
    Signal.MARKING_FAILED: status.HTTP_500_INTERNAL_SERVER_ERROR,
}


async def _retention_loop(app: FastAPI, settings: Settings) -> None:
    """Checks for results past their retention period. Removes nothing unless the coordinator
    switched automatic removal on (see controllers/retention.py)."""
    while True:
        await asyncio.sleep(settings.RETENTION_CHECK_MINUTES * 60)
        try:
            await run_auto_purge(app.state.db, datetime.now(UTC))
        except Exception:  # keep checking; the next pass retries
            logger.exception("retention.check_failed")


class GuardMiddleware(BaseHTTPMiddleware):
    """Network allowlist, same-origin check on writes, security headers, request IDs, and the
    renewed sign-in cookies when a request renewed them."""

    def __init__(self, app: FastAPI, settings: Settings) -> None:
        super().__init__(app)
        self.settings = settings
        self.networks = settings.WEB_ALLOWED_NETWORKS

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        request_id = uuid.uuid4().hex[:12]
        request.state.request_id = request_id
        if not self._allowed(request):
            response: Response = PlainTextResponse(
                message(Signal.NETWORK_NOT_ALLOWED), status_code=status.HTTP_403_FORBIDDEN
            )
        elif request.method in UNSAFE_METHODS and not self._same_origin(request):
            response = PlainTextResponse(
                message(Signal.CSRF_FAILED), status_code=status.HTTP_403_FORBIDDEN
            )
        else:
            response = await call_next(request)
            renewed = getattr(request.state, "renewed_tokens", None)
            if renewed is not None:
                set_sign_in(response, self.settings, renewed)
        response.headers["X-Request-ID"] = request_id
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    def _allowed(self, request: Request) -> bool:
        host = request.client.host if request.client else None
        try:
            address = ipaddress.ip_address(host) if host else None
        except ValueError:
            return False
        return address is not None and any(address in net for net in self.networks)

    @staticmethod
    def _same_origin(request: Request) -> bool:
        origin = request.headers.get("origin")
        if origin is None:  # non-browser clients and old browsers; CSRF tokens still apply
            return True
        parts = urlsplit(origin)
        return parts.netloc == request.headers.get("host") and parts.scheme in ("http", "https")


async def refresh_ops(app: FastAPI, settings: Settings) -> None:
    """Read the operational snapshot for the metrics listener (one short read)."""
    async with app.state.db.sessionmaker() as session:
        snapshot = await ops_snapshot(
            session,
            datetime.now(UTC),
            timedelta(minutes=settings.LOGIN_FAILURE_WINDOW_MINUTES),
        )
    if settings.BACKUP_DIR is not None:
        status = await asyncio.to_thread(backup_status, settings.BACKUP_DIR)
        snapshot = dataclasses.replace(snapshot, backups=status)
    OPS.snapshot = snapshot


async def _ops_loop(app: FastAPI, settings: Settings) -> None:
    while True:
        try:
            await refresh_ops(app, settings)
        except Exception:  # monitoring must never take the pages down; the next pass retries
            logger.exception("metrics.refresh_failed")
        await asyncio.sleep(settings.METRICS_REFRESH_SECONDS)


def create_web_app(settings: Settings) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if getattr(app.state, "db", None) is None:  # tests may inject their own
            app.state.db = open_database(settings)
        tasks = [asyncio.create_task(_retention_loop(app, settings))]
        if settings.WEB_METRICS_PORT is not None:
            tasks.append(asyncio.create_task(_ops_loop(app, settings)))
        yield
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await app.state.db.close()

    app = FastAPI(
        title=settings.APP_NAME,
        version=settings.APP_VERSION,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings
    app.state.passwords = Passwords(settings)
    app.state.db = None
    app.add_middleware(GuardMiddleware, settings=settings)
    app.add_middleware(HttpMetrics)  # outermost: also times refusals by the guard
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    app.include_router(health.router)
    app.include_router(routes_auth.router)
    app.include_router(routes_subjects.router)
    app.include_router(routes_recipes.router)
    app.include_router(routes_admin.router)
    app.include_router(routes_engine.router)
    app.include_router(routes_results.router)
    zone = settings.zone

    def local(dt: datetime | str | None, fmt: str = "%Y-%m-%d %H:%M") -> str:
        """A time in the institute's zone; also takes the ISO strings stored in reports."""
        if isinstance(dt, str):
            dt = datetime.fromisoformat(dt)
        return dt.astimezone(zone).strftime(fmt) if dt is not None else ""

    templates.env.filters["local"] = local
    templates.env.globals["timezone_name"] = settings.TIMEZONE
    templates.env.globals["now"] = lambda: datetime.now(UTC)

    @app.exception_handler(LoginRequired)
    async def _login(request: Request, exc: LoginRequired) -> Response:
        return RedirectResponse(f"/login?next={exc.next_path}", status.HTTP_303_SEE_OTHER)

    @app.exception_handler(PasswordConfirmRequired)
    async def _confirm(request: Request, exc: PasswordConfirmRequired) -> Response:
        return RedirectResponse(
            f"/confirm-password?next={quote(exc.back, safe='/')}", status.HTTP_303_SEE_OTHER
        )

    @app.exception_handler(SignalError)
    async def _signal(request: Request, exc: SignalError) -> Response:
        code = _STATUS_FOR.get(exc.signal, status.HTTP_400_BAD_REQUEST)
        return templates.TemplateResponse(
            request, "error.html", {"signal": exc.signal, "detail": exc.detail}, status_code=code
        )

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception) -> Response:
        request_id = getattr(request.state, "request_id", "-")
        logger.exception("web.unhandled_error", extra={"request_id": request_id})
        return HTMLResponse(
            templates.get_template("error.html").render(
                request=request, signal=None, detail="", request_id=request_id
            ),
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    return app
