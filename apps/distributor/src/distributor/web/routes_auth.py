from datetime import UTC, datetime
from urllib.parse import urlsplit, urlunsplit

from fastapi import APIRouter, Depends, Form, Request, status
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from distributor.controllers.admin import AdminController, AdminError
from distributor.controllers.auth import AuthController, SignedIn
from distributor.enums import UserRole
from distributor.security import Passwords
from distributor.settings import Settings
from distributor.signals import Signal, SignalError
from distributor.web.deps import (
    current_user,
    get_passwords,
    get_session,
    get_settings,
    require_csrf,
)
from distributor.web.templating import safe_next, safe_path, templates

router = APIRouter(tags=["Sign-in"])

USERNAME_MAX = 64
PASSWORD_MAX = 256


@router.get("/")
async def root() -> Response:
    return RedirectResponse("/subjects", status.HTTP_303_SEE_OTHER)


@router.get("/login")
async def login_page(request: Request, next: str | None = None) -> Response:
    return templates.TemplateResponse(request, "login.html", {"next": safe_next(next)})


@router.post("/login")
async def login(
    request: Request,
    username: str = Form(max_length=USERNAME_MAX),
    password: str = Form(max_length=PASSWORD_MAX),
    next: str = Form("/subjects"),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    passwords: Passwords = Depends(get_passwords),
) -> Response:
    ip = request.client.host if request.client else "unknown"
    controller = AuthController(session, settings, passwords)
    try:
        token, _ = await controller.login(username, password, ip, datetime.now(UTC))
    except SignalError as exc:
        return templates.TemplateResponse(
            request,
            "login.html",
            {"next": safe_next(next), "signal": exc.signal, "username": username},
            status_code=status.HTTP_401_UNAUTHORIZED
            if exc.signal is Signal.BAD_CREDENTIALS
            else status.HTTP_429_TOO_MANY_REQUESTS,
        )
    response = RedirectResponse(safe_next(next), status.HTTP_303_SEE_OTHER)
    response.set_cookie(
        settings.SESSION_COOKIE_NAME,
        token,
        max_age=settings.SESSION_TTL_MINUTES * 60,
        httponly=True,
        secure=settings.SESSION_COOKIE_SECURE,
        samesite="lax",
        path="/",
    )
    return response


@router.post("/logout")
async def logout(
    request: Request,
    signed_in: SignedIn = Depends(require_csrf),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    passwords: Passwords = Depends(get_passwords),
) -> Response:
    token = request.cookies.get(settings.SESSION_COOKIE_NAME)
    await AuthController(session, settings, passwords).logout(token, signed_in.user.username)
    response = RedirectResponse("/login", status.HTTP_303_SEE_OTHER)
    response.delete_cookie(settings.SESSION_COOKIE_NAME, path="/")
    return response


@router.get("/account/password")
async def password_page(request: Request, signed_in: SignedIn = Depends(current_user)) -> Response:
    return templates.TemplateResponse(
        request, "account_password.html", {"user": signed_in.user, "section": "account"}
    )


@router.post("/account/password")
async def change_password(
    request: Request,
    current: str = Form(max_length=PASSWORD_MAX),
    new: str = Form(max_length=PASSWORD_MAX),
    repeat: str = Form(max_length=PASSWORD_MAX),
    signed_in: SignedIn = Depends(require_csrf),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    passwords: Passwords = Depends(get_passwords),
) -> Response:
    error = None
    if new != repeat:
        error = "the two new passwords are different"
    else:
        try:
            await AdminController(session, settings, passwords).change_own_password(
                signed_in.user, current, new
            )
        except AdminError as exc:
            error = str(exc)
    return templates.TemplateResponse(
        request,
        "account_password.html",
        {"user": signed_in.user, "section": "account", "error": error, "changed": error is None},
        status_code=status.HTTP_400_BAD_REQUEST if error else status.HTTP_200_OK,
    )


@router.get("/confirm-password")
async def confirm_page(
    request: Request,
    next: str | None = None,
    signed_in: SignedIn = Depends(current_user),
    settings: Settings = Depends(get_settings),
) -> Response:
    return templates.TemplateResponse(
        request,
        "confirm_password.html",
        {
            "user": signed_in.user,
            "section": _section(signed_in),
            "next": safe_path(next, _home(signed_in)),
            "minutes": settings.PASSWORD_CONFIRM_MINUTES,
        },
    )


def _home(signed_in: SignedIn) -> str:
    return "/admin" if signed_in.user.role is UserRole.ADMIN else "/subjects"


def _section(signed_in: SignedIn) -> str:
    return "admin" if signed_in.user.role is UserRole.ADMIN else "subjects"


@router.post("/confirm-password")
async def confirm_password(
    request: Request,
    password: str = Form(max_length=PASSWORD_MAX),
    next: str = Form(""),
    signed_in: SignedIn = Depends(require_csrf),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    passwords: Passwords = Depends(get_passwords),
) -> Response:
    target = safe_path(next, _home(signed_in))
    token = request.cookies.get(settings.SESSION_COOKIE_NAME, "")
    ip = request.client.host if request.client else "unknown"
    try:
        await AuthController(session, settings, passwords).confirm_password(
            token, signed_in.user, password, ip, datetime.now(UTC)
        )
    except SignalError as exc:
        if exc.signal is Signal.TOO_MANY_ATTEMPTS:  # the session was ended
            response = RedirectResponse("/login", status.HTTP_303_SEE_OTHER)
            response.delete_cookie(settings.SESSION_COOKIE_NAME, path="/")
            return response
        return templates.TemplateResponse(
            request,
            "confirm_password.html",
            {
                "user": signed_in.user,
                "section": _section(signed_in),
                "next": target,
                "minutes": settings.PASSWORD_CONFIRM_MINUTES,
                "signal": Signal.PASSWORD_WRONG,
            },
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    return RedirectResponse(_with_done(target, "password_confirmed"), status.HTTP_303_SEE_OTHER)


def _with_done(path: str, code: str) -> str:
    parts = urlsplit(path)
    query = f"{parts.query}&done={code}" if parts.query else f"done={code}"
    return urlunsplit(("", "", parts.path, query, ""))
