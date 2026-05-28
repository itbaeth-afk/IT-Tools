"""FastAPI application entry point.

Wires up:
  * the database (create_all on startup, seeds the default assignment mode),
  * a session-cookie auth guard for the web dashboard,
  * the Apps Script-compatible /exec endpoint used by the PowerShell collector,
  * the web dashboard routes (Jinja2).
"""
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import RedirectResponse

from .config import get_settings
from .database import Base, SessionLocal, engine
from .models import AssignmentMode, Setting
from .routers import legacy, web

settings = get_settings()

# Resolve paths relative to the backend/ directory (works in both `uvicorn
# app.main:app` from backend/ and inside the Docker image where /app = backend/).
BACKEND_DIR = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = BACKEND_DIR / "app" / "templates"
STATIC_DIR = BACKEND_DIR / "app" / "static"


def _create_schema_and_seed() -> None:
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        if not db.get(Setting, "assignment_mode"):
            db.add(Setting(key="assignment_mode", value=AssignmentMode.SELF_PULL))
            db.commit()
    finally:
        db.close()


_create_schema_and_seed()

app = FastAPI(title=settings.app_name)


class AuthGuardMiddleware(BaseHTTPMiddleware):
    """Redirects unauthenticated browser requests to /login.

    /exec and /api/* don't need a session — they authenticate via API token
    (handled in the route / dependency itself).
    """

    PUBLIC_PREFIXES = ("/static", "/exec", "/api", "/healthz")
    PUBLIC_PATHS = {"/login", "/logout"}

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if (
            path in self.PUBLIC_PATHS
            or any(path.startswith(p) for p in self.PUBLIC_PREFIXES)
        ):
            return await call_next(request)
        if not request.session.get("user"):
            return RedirectResponse(url="/login", status_code=303)
        return await call_next(request)


# Middleware order: add AuthGuard first so SessionMiddleware ends up *outer*
# and the session is populated before AuthGuard inspects it.
app.add_middleware(AuthGuardMiddleware)
app.add_middleware(SessionMiddleware, secret_key=settings.session_secret)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True, "app": settings.app_name}


app.include_router(legacy.router)
app.include_router(web.router)
