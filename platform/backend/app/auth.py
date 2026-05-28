"""Dashboard auth (single shared IT account) + API token check.

The web dashboard uses a session cookie; the /exec and /api endpoints use the
shared API token instead (that's how the PowerShell collector and, later, the
Telegram bot authenticate).
"""
from fastapi import Header, HTTPException, Request

from .config import get_settings

settings = get_settings()


def is_logged_in(request: Request) -> bool:
    return bool(request.session.get("user"))


def check_credentials(username: str, password: str) -> bool:
    return username == settings.admin_username and password == settings.admin_password


def require_api_token(x_api_token: str | None = Header(default=None)) -> None:
    """Dependency for REST /api routes."""
    if x_api_token != settings.api_token:
        raise HTTPException(status_code=401, detail="Unauthorized")
