"""The two sign-in cookies, set and cleared in one place."""

from fastapi.responses import Response

from distributor.controllers.auth import Tokens
from distributor.settings import Settings


def set_sign_in(response: Response, settings: Settings, tokens: Tokens) -> None:
    """HttpOnly (no script can read them), Secure (HTTPS only), SameSite=Strict (never sent on a
    request another site starts)."""
    response.set_cookie(
        settings.SESSION_COOKIE_NAME,
        tokens.access,
        max_age=settings.ACCESS_TOKEN_MINUTES * 60,
        httponly=True,
        secure=settings.SESSION_COOKIE_SECURE,
        samesite="strict",
        path="/",
    )
    if tokens.refresh is not None:
        response.set_cookie(
            settings.REFRESH_COOKIE_NAME,
            tokens.refresh,
            max_age=settings.SESSION_TTL_MINUTES * 60,
            httponly=True,
            secure=settings.SESSION_COOKIE_SECURE,
            samesite="strict",
            path="/",
        )


def clear_sign_in(response: Response, settings: Settings) -> None:
    for name in (settings.SESSION_COOKIE_NAME, settings.REFRESH_COOKIE_NAME):
        response.delete_cookie(name, path="/", secure=settings.SESSION_COOKIE_SECURE, httponly=True)
