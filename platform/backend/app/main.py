"""FastAPI application entry point.

Wires up:
  * the database (create_all on startup, seeds the default assignment mode),
  * a session-cookie auth guard for the web dashboard,
  * the Apps Script-compatible /exec endpoint used by the PowerShell collector,
  * the web dashboard routes (Jinja2),
  * the Telegram bot worker thread (Phase 3) — only when a token is configured.
"""
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import inspect, text
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import PlainTextResponse, RedirectResponse

import threading
import time

from .auth import hash_password
from .config import get_settings
from .database import Base, SessionLocal, engine
from .models import (
    Antivirus,
    Asset,
    AssetTypeOption,
    AssignmentMode,
    Department,
    Priority,
    Consumable,
    ConsumableIssue,
    Setting,
    StockMaster,
    StockMasterKind,
    TicketCategory,
    TicketResult,
    TicketResultOption,
    TicketTopic,
    User,
    UserRole,
)
from .routers import auth_api, endpoint, legacy, stock, web


# === Warranty / AV expiry notification worker ================================

def _warranty_checker_loop() -> None:
    """Background thread: daily check for expiring warranties/AV licenses.
    Sends one web notification at T-3 days and one at T-0 (expired).
    Also cleans up read notifications older than 30 days and auto-purges
    DONE tickets older than 3 years when auto_purge_enabled == "1".
    """
    from datetime import date
    from .models import (
        Asset, Notification, NotificationOutbox, Ticket, TicketEvent,
        TicketKnowledge, TicketKnowledgeFeedback, TicketResolutionLog,
        TicketResolutionLogRevision, TicketStatus, User, WebNotificationKind,
    )
    from .assignment import get_setting, web_notify

    log = logging.getLogger("uvicorn.error")
    time.sleep(5)  # let DB initialise on first boot
    while True:
        try:
            with SessionLocal() as db:
                now = datetime.now()
                today = date.today()

                # Auto-delete read notifications older than 30 days
                db.query(Notification).filter(
                    Notification.read_at.isnot(None),
                    Notification.read_at < now - timedelta(days=30),
                ).delete(synchronize_session=False)
                db.commit()

                # Auto-purge DONE tickets older than 3 years (IATF 16949).
                # Isolated in its own try/except -- a failure here must not
                # poison the shared `db` session (an uncaught IntegrityError
                # leaves the transaction aborted) and skip the warranty/AV
                # expiry checks that run later in this same loop iteration.
                if get_setting(db, "auto_purge_enabled", "0") == "1":
                    try:
                        cutoff = datetime(today.year - 3, today.month, today.day)
                        old_ids = [
                            row[0] for row in db.query(Ticket.id).filter(
                                Ticket.created_at < cutoff,
                                Ticket.status == TicketStatus.DONE,
                            ).all()
                        ]
                        if old_ids:
                            # NotificationOutbox.ticket_id also FKs to tickets.id
                            # with no cascade -- see /settings/data-purge fix.
                            db.query(NotificationOutbox).filter(NotificationOutbox.ticket_id.in_(old_ids)).delete(synchronize_session=False)
                            db.query(TicketEvent).filter(TicketEvent.ticket_id.in_(old_ids)).delete(synchronize_session=False)
                            # TicketKnowledge.source_ticket_id FKs here too --
                            # null it out (don't delete the knowledge row),
                            # same reasoning as /settings/data-purge.
                            db.query(TicketKnowledge).filter(TicketKnowledge.source_ticket_id.in_(old_ids)).update(
                                {"source_ticket_id": None}, synchronize_session=False
                            )
                            # TicketKnowledgeFeedback.viewing_ticket_id FKs
                            # here too -- same detach-don't-destroy treatment.
                            db.query(TicketKnowledgeFeedback).filter(
                                TicketKnowledgeFeedback.viewing_ticket_id.in_(old_ids)
                            ).update({"viewing_ticket_id": None}, synchronize_session=False)
                            # TicketResolutionLog(Revision) FKs here too --
                            # no meaning without their ticket, deleted outright.
                            old_log_ids = [
                                row[0] for row in db.query(TicketResolutionLog.id).filter(
                                    TicketResolutionLog.ticket_id.in_(old_ids)
                                ).all()
                            ]
                            if old_log_ids:
                                db.query(TicketResolutionLogRevision).filter(
                                    TicketResolutionLogRevision.log_id.in_(old_log_ids)
                                ).delete(synchronize_session=False)
                            db.query(TicketResolutionLog).filter(
                                TicketResolutionLog.ticket_id.in_(old_ids)
                            ).delete(synchronize_session=False)
                            purged = db.query(Ticket).filter(Ticket.id.in_(old_ids)).delete(synchronize_session=False)
                            db.commit()
                            log.info("Auto-purge: deleted %d DONE tickets older than 3 years", purged)
                    except Exception:
                        db.rollback()
                        log.exception("Auto-purge error")

                # Same isolated-try/except reasoning as auto-purge above --
                # an uncaught error here must not poison the shared `db`
                # session and skip the warranty/AV checks below it.
                try:
                    from .endpoint_control import cleanup_expired_exports
                    cleanup_expired_exports(db)
                except Exception:
                    db.rollback()
                    log.exception("Endpoint log-export cleanup error")

                admin_ids = [
                    row[0] for row in
                    db.query(User.id).filter(User.is_active == True).all()
                ]
                if admin_ids:
                    for trigger_days in (3, 0):
                        target = today + timedelta(days=trigger_days)
                        checks = [
                            (Asset.warranty_expiry,  WebNotificationKind.WARRANTY_EXPIRING,  "ประกัน"),
                            (Asset.antivirus_expiry, WebNotificationKind.ANTIVIRUS_EXPIRING, "Antivirus"),
                        ]
                        for field, kind, label in checks:
                            for asset in db.query(Asset).filter(field == target).all():
                                if asset.employee:
                                    who = asset.employee.name
                                    if asset.employee.department:
                                        who += f" {asset.employee.department}"
                                else:
                                    who = asset.pc_name or asset.device_code or asset.serial_number or f"#{asset.id}"
                                link = f"/assets/{asset.id}"
                                if trigger_days == 0:
                                    title = f"{label}หมดอายุแล้ว: {who}"
                                    body  = f"{label}ของ {who} หมดอายุวันนี้"
                                else:
                                    title = f"{label}ใกล้หมดอายุ: {who}"
                                    body  = f"{label}ของ {who} จะหมดอายุในอีก {trigger_days} วัน"
                                # Dedup on (kind, link, title) instead of an embedded
                                # marker string in body -- title already differs
                                # deterministically between the T-3 and T-0 trigger,
                                # so this is exactly as unique without leaking an
                                # internal tag into what the admin actually reads
                                # (previously showed literally as
                                # "... [dedup:antivirus_expiring_34_3d]" in the bell).
                                if db.query(Notification).filter(
                                    Notification.kind == kind,
                                    Notification.link == link,
                                    Notification.title == title,
                                ).first():
                                    continue
                                for uid in admin_ids:
                                    web_notify(db, uid, kind, title, body=body, link=link)
                    db.commit()
        except Exception:
            log.exception("Warranty checker error")
        time.sleep(86400)  # run once per day


def _start_warranty_checker() -> None:
    threading.Thread(target=_warranty_checker_loop, name="warranty-checker", daemon=True).start()

# Defaults seeded on first boot. Each list has its own Setting flag
# (`*_seeded`) so a user's later deletions stick -- we never re-seed.
_DEFAULT_ANTIVIRUSES = (
    "ESET NOD32", "Kaspersky", "Windows Defender", "Bitdefender",
    "McAfee", "Trend Micro", "Norton 360", "Avast", "AVG", "Sophos",
)

# Pulled from docs/FIX บัญชีรายชื่ออุปกรณ 2025.xlsx -- the org's existing
# inventory sheet. Admins can add/edit/delete from Settings → ตัวเลือก.
_DEFAULT_DEPARTMENTS = (
    "AC", "ENG", "HR1", "IT", "MK", "MT1", "PD2", "PL1", "PL2", "QC2", "QMS",
)

# Default repair topics offered by the Telegram bot. Admins can add / edit /
# delete from Settings → หัวข้อแจ้งซ่อม. (name, category, priority)
_DEFAULT_TOPICS = (
    ("เน็ตช้า / ใช้งานไม่ได้", TicketCategory.NETWORK, Priority.HIGH),
    ("เปิดเครื่องไม่ติด", TicketCategory.HARDWARE, Priority.HIGH),
    ("คอมค้าง / เครื่องช้า", TicketCategory.HARDWARE, Priority.NORMAL),
    ("จอ / ภาพมีปัญหา", TicketCategory.HARDWARE, Priority.NORMAL),
    ("เมาส์ / คีย์บอร์ดเสีย", TicketCategory.HARDWARE, Priority.NORMAL),
    ("ปริ้นเตอร์ใช้ไม่ได้", TicketCategory.HARDWARE, Priority.NORMAL),
    ("โปรแกรมใช้งานไม่ได้", TicketCategory.SOFTWARE, Priority.NORMAL),
    ("ลงโปรแกรมเพิ่ม", TicketCategory.SOFTWARE, Priority.LOW),
    ("ลืมรหัสผ่าน / Login ไม่เข้า", TicketCategory.SOFTWARE, Priority.HIGH),
    ("อื่น ๆ", TicketCategory.OTHER, Priority.NORMAL),
)

# The 3 built-in "ผลการดำเนินการ" options -- `value` is fixed to
# TicketResult.DONE/DUPLICATE/WAITING_PARTS so every other spot in the app
# that still special-cases one of these 3 literal strings (DUPLICATE's
# downtime=None rule, the seeding check itself) keeps working unchanged.
# (name, value, requires_root_cause, count_in_mttr, include_in_ai,
#  allow_save, allow_save_and_close, sort_order) -- "บันทึกและปิดงาน" IS a
# per-option flag again (reintroduced 2026-09-17, see CLAUDE.md "'บันทึกและ
# ปิดงาน' checkbox reintroduced" -- the seeded DONE row is the one option
# this can never be turned off for, enforced in web.py, not here).
_DEFAULT_TICKET_RESULT_OPTIONS = (
    ("เสร็จสิ้น ปิดงาน", TicketResult.DONE, True, True, True, True, True, 0),
    ("งานซ้ำ", TicketResult.DUPLICATE, False, False, False, False, True, 1),
    ("รออะไหล่", TicketResult.WAITING_PARTS, False, True, True, True, True, 2),
)

# The 8 asset types this app has always hardcoded (see models.py's AssetType
# class) -- seeded once as real, admin-editable AssetTypeOption rows so a
# fresh install (and every existing one, on next boot after upgrading) keeps
# working identically with zero manual setup. "Other" is the one row code
# depends on always existing (see AssetTypeOption's own docstring), so it's
# the only one seeded with is_system=True.
_DEFAULT_ASSET_TYPES = (
    ("PC", False), ("Notebook", False), ("Monitor", False), ("Printer", False),
    ("UPS", False), ("Network", False), ("Server", False), ("Other", True),
)

# Seed values for the stock module's master lists (StockMasterKind).
_DEFAULT_STOCK_MASTERS = {
    StockMasterKind.CATEGORY: ("เมาส์", "คีย์บอร์ด", "จอมอนิเตอร์", "หูฟัง", "กล้องเว็บแคม",
                               "สายเคเบิล", "อุปกรณ์ USB", "อะแดปเตอร์", "อื่น ๆ"),
    StockMasterKind.UNIT: ("ชิ้น", "ตัว", "อัน", "ชุด", "กล่อง", "เส้น"),
}
# The old hardcoded ConsumableCategory keys, mapped to the Thai labels the
# category master list now uses -- applied once to existing rows.
_LEGACY_CATEGORY_LABELS = {
    "mouse": "เมาส์", "keyboard": "คีย์บอร์ด", "headset": "หูฟัง", "webcam": "กล้องเว็บแคม",
    "cable": "สายเคเบิล", "usb": "อุปกรณ์ USB", "adapter": "อะแดปเตอร์", "other": "อื่น ๆ",
}


def _ensure_columns() -> None:
    """Add model columns that are missing from tables that already exist.
    create_all() only creates missing tables, so the stock-module columns on
    consumables / consumable_issues would otherwise need a hand-run ALTER on
    every deployment. Columns are added without their FK constraint (a plain
    integer is enough for the ORM); the server_default keeps NOT NULL valid
    for existing rows."""
    insp = inspect(engine)
    for model in (Asset, Consumable, ConsumableIssue, User):
        table = model.__table__
        if not insp.has_table(table.name):
            continue
        existing = {c["name"] for c in insp.get_columns(table.name)}
        for col in table.columns:
            if col.name in existing:
                continue
            ddl = f"ALTER TABLE {table.name} ADD COLUMN {col.name} {col.type.compile(engine.dialect)}"
            if col.server_default is not None:
                ddl += f" DEFAULT '{col.server_default.arg}' NOT NULL"
            with engine.begin() as conn:
                conn.execute(text(ddl))
    # category grew from VARCHAR(30) to VARCHAR(100) for free-text master values.
    dialect = engine.dialect.name
    if dialect in ("postgresql", "mysql") and insp.has_table("consumables"):
        length = next((getattr(c["type"], "length", None) for c in insp.get_columns("consumables")
                       if c["name"] == "category"), None)
        if length is not None and length < 100:
            ddl = ("ALTER TABLE consumables ALTER COLUMN category TYPE VARCHAR(100)"
                   if dialect == "postgresql" else
                   "ALTER TABLE consumables MODIFY category VARCHAR(100) NOT NULL")
            with engine.begin() as conn:
                conn.execute(text(ddl))


settings = get_settings()

# Resolve paths relative to the backend/ directory (works in both `uvicorn
# app.main:app` from backend/ and inside the Docker image where /app = backend/).
BACKEND_DIR = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = BACKEND_DIR / "app" / "templates"
STATIC_DIR = BACKEND_DIR / "app" / "static"


def _create_schema_and_seed() -> None:
    # AI Mode's ticket_knowledge.embedding is a real pgvector column on
    # Postgres (see models.py's _EmbeddingType / CLAUDE.md "AI Mode
    # knowledge base") -- the `vector` type doesn't exist until this
    # extension is created, and create_all() below would fail creating
    # the table on a brand-new Postgres DB without it. Gated on dialect
    # so this never runs (and never needs to) against the MySQL rollback
    # path or the SQLite dev DB, neither of which use this column type.
    if engine.dialect.name == "postgresql":
        with engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    Base.metadata.create_all(bind=engine)
    _ensure_columns()
    db = SessionLocal()
    try:
        if not db.get(Setting, "assignment_mode"):
            db.add(Setting(key="assignment_mode", value=AssignmentMode.SELF_PULL))
        if not db.get(Setting, "antiviruses_seeded"):
            existing = {a.name.lower() for a in db.query(Antivirus).all()}
            for name in _DEFAULT_ANTIVIRUSES:
                if name.lower() not in existing:
                    db.add(Antivirus(name=name))
            db.add(Setting(key="antiviruses_seeded", value="1"))
        if not db.get(Setting, "departments_seeded"):
            existing = {d.name.lower() for d in db.query(Department).all()}
            for name in _DEFAULT_DEPARTMENTS:
                if name.lower() not in existing:
                    db.add(Department(name=name))
            db.add(Setting(key="departments_seeded", value="1"))
        if not db.get(Setting, "topics_seeded"):
            existing = {t.name.lower() for t in db.query(TicketTopic).all()}
            for i, (name, cat, prio) in enumerate(_DEFAULT_TOPICS):
                if name.lower() not in existing:
                    db.add(TicketTopic(name=name, category=cat,
                                       priority=prio, sort_order=i))
            db.add(Setting(key="topics_seeded", value="1"))
        if not db.get(Setting, "ticket_result_options_seeded"):
            existing = {o.value for o in db.query(TicketResultOption).all()}
            for name, value, req_rc, mttr, ai, save, save_close, order in _DEFAULT_TICKET_RESULT_OPTIONS:
                if value not in existing:
                    db.add(TicketResultOption(
                        name=name, value=value, requires_root_cause=req_rc,
                        count_in_mttr=mttr, include_in_ai=ai, allow_save=save,
                        allow_save_and_close=save_close,
                        is_system=True, sort_order=order,
                    ))
            db.add(Setting(key="ticket_result_options_seeded", value="1"))
        if not db.get(Setting, "asset_types_seeded"):
            existing = {t.name.lower() for t in db.query(AssetTypeOption).all()}
            for i, (name, is_system) in enumerate(_DEFAULT_ASSET_TYPES):
                if name.lower() not in existing:
                    db.add(AssetTypeOption(name=name, is_system=is_system, sort_order=i))
            db.add(Setting(key="asset_types_seeded", value="1"))
        if not db.get(Setting, "stock_masters_seeded"):
            existing = {(m.kind, m.name) for m in db.query(StockMaster).all()}
            for kind, names in _DEFAULT_STOCK_MASTERS.items():
                for i, name in enumerate(names):
                    if (kind, name) not in existing:
                        db.add(StockMaster(kind=kind, name=name, sort_order=i))
            for old, label in _LEGACY_CATEGORY_LABELS.items():
                db.query(Consumable).filter(Consumable.category == old).update(
                    {Consumable.category: label}, synchronize_session=False)
            db.add(Setting(key="stock_masters_seeded", value="1"))
        # Bootstrap the first admin so a fresh database has someone to log in
        # as. Uses ADMIN_USERNAME / ADMIN_PASSWORD from .env (defaults
        # admin/admin) but marks must_change_password=true so the first login
        # is forced to set a real password before doing anything else.
        if db.query(User).count() == 0:
            initial = User(
                username=settings.admin_username,
                password_hash=hash_password(settings.admin_password),
                full_name="แอดมิน",
                # First user is supervisor so they can access Settings on
                # day one. They can demote themselves or promote others
                # via the Settings → staff tab later.
                role=UserRole.SUPERVISOR,
                is_active=True,
                is_locked=False,
                must_change_password=True,
            )
            db.add(initial)
        db.commit()
    finally:
        db.close()


_create_schema_and_seed()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Telegram bot runs in a daemon thread (long-polling, no inbound HTTPS
    # needed — fine for TrueNAS behind NAT). Token comes from the Setting
    # table first (admin-managed via /settings?tab=system), with the .env
    # var as the fallback for fresh installs. The bot can be hot-restarted
    # later from the UI without restarting this process.
    log = logging.getLogger("uvicorn.error")
    try:
        from . import runtime_config, telegram_bot
        with SessionLocal() as db:
            token = runtime_config.telegram_token(db)
        if token:
            telegram_bot.start_in_background(token)
            log.info("Telegram bot worker started.")
        else:
            log.info("Telegram token not set — bot worker disabled "
                     "(set in /settings?tab=system or TELEGRAM_BOT_TOKEN).")
    except Exception:
        log.exception("Failed to start Telegram bot worker.")
    try:
        _start_warranty_checker()
        log.info("Warranty checker started.")
    except Exception:
        log.exception("Failed to start warranty checker.")
    try:
        yield
    finally:
        try:
            from . import telegram_bot
            telegram_bot.stop()
        except Exception:
            pass


app = FastAPI(title=settings.app_name, lifespan=lifespan)


class AuthGuardMiddleware(BaseHTTPMiddleware):
    """Redirects unauthenticated browser requests to /login.

    /exec and /api/* don't need a session — they authenticate via API token
    (handled in the route / dependency itself). When a logged-in user has
    must_change_password set in their session, they're routed to
    /change-password until they set a new password.

    Also enforces:
      * **TOTP challenge gate**: a session that passed password but hasn't
        completed the second factor (`session.totp_pending`) can only hit
        `/totp-challenge` and `/logout` until it does.
      * **Idle timeout**: if `last_activity` is older than
        `settings.session_idle_minutes` we drop the session and bounce to
        /login. `last_activity` is refreshed on every authenticated GET so
        active users don't get logged out mid-task.
    """

    PUBLIC_PREFIXES = ("/static", "/exec", "/api", "/healthz")
    PUBLIC_PATHS = {
        "/login", "/logout", "/forgot-password", "/reset-password",
        "/totp-challenge", "/robots.txt", "/favicon.ico",
        "/login-qr", "/login-qr/status",
        "/branding/logo", "/branding/font",
    }
    # Anything under these URL prefixes requires role=supervisor. Admins
    # who try to hit these get the 403 branded error page. The Settings
    # nav link is also hidden from non-supervisors (defense in depth).
    SUPERVISOR_PREFIXES = (
        "/settings", "/users/", "/employees/", "/options/",
        "/topics/", "/system/", "/endpoint-control",
    )

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if (
            path in self.PUBLIC_PATHS
            or any(path.startswith(p) for p in self.PUBLIC_PREFIXES)
        ):
            return await call_next(request)

        # Employee self-service session (see auth.py's LoginQrToken /
        # web.py's /login-qr) -- granted without ever touching a real User
        # row, so it must never fall into the User-session checks below.
        # Allow-list, not block-list: only the ticket-creation page and
        # logout, everything else bounces back there.
        if request.session.get("employee_session"):
            if path not in ("/tickets/new", "/logout"):
                return RedirectResponse(url="/tickets/new", status_code=303)
            last_iso = request.session.get("last_activity")
            now = datetime.utcnow()
            if last_iso:
                try:
                    last = datetime.fromisoformat(last_iso)
                except ValueError:
                    last = None
                if last and (now - last) > timedelta(minutes=settings.session_idle_minutes):
                    request.session.clear()
                    return RedirectResponse(url="/login-qr", status_code=303)
            request.session["last_activity"] = now.isoformat()
            return await call_next(request)

        # Half-logged-in: passed password, owes TOTP. Anything other than
        # the challenge / logout pages bounces back to the challenge.
        if request.session.get("totp_pending"):
            return RedirectResponse(url="/totp-challenge", status_code=303)

        if not request.session.get("user"):
            return RedirectResponse(url="/login", status_code=303)

        # Idle timeout
        last_iso = request.session.get("last_activity")
        now = datetime.utcnow()
        if last_iso:
            try:
                last = datetime.fromisoformat(last_iso)
            except ValueError:
                last = None
            if last and (now - last) > timedelta(minutes=settings.session_idle_minutes):
                request.session.clear()
                return RedirectResponse(
                    url="/login?msg=หมดเวลาเซสชัน — กรุณาเข้าสู่ระบบใหม่&kind=warning",
                    status_code=303,
                )
        request.session["last_activity"] = now.isoformat()

        if (
            request.session.get("must_change_password")
            and path != "/change-password"
        ):
            return RedirectResponse(url="/change-password", status_code=303)

        # Supervisor-only paths. HTTPException raised from middleware
        # bypasses FastAPI's global exception_handler, so we render the
        # 403 page directly here.
        if any(path.startswith(p) for p in self.SUPERVISOR_PREFIXES):
            if request.session.get("role") != "supervisor":
                return _render_error(
                    request, 403,
                    detail="หน้านี้สำหรับหัวหน้าเท่านั้น",
                )

        return await call_next(request)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Defense-in-depth response headers.

    None of these stop a determined attacker on their own; together they
    raise the cost of common opportunistic attacks (clickjacking, MIME
    sniffing, info leakage through referer, drive-by feature use) to the
    point that the app is no longer the soft target on the network.

    Intentionally NOT included:
      * Strict-Transport-Security  — TrueNAS handles TLS at the reverse
        proxy; HSTS belongs there.
      * Content-Security-Policy    — our pages use inline scripts (chart
        config, edit-mode toggle, carousel pause) and inline styles
        (jinja-rendered data attrs). A CSP would either be ineffectively
        permissive ('unsafe-inline') or break the app; revisit when the
        front-end is refactored to no-inline.
    """

    async def dispatch(self, request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        # Lock down features we never use so a future XSS can't enable
        # camera/mic/geo. Keep clipboard for the "copy secret" in /totp-setup.
        response.headers["Permissions-Policy"] = (
            "camera=(), microphone=(), geolocation=(), "
            "payment=(), usb=(), magnetometer=(), gyroscope=(), "
            "accelerometer=(), interest-cohort=()"
        )
        return response


# Middleware order: add AuthGuard first so SessionMiddleware ends up *outer*
# and the session is populated before AuthGuard inspects it. Security headers
# go on every response, including error ones, so they sit at the outermost
# tier of our stack.
app.add_middleware(AuthGuardMiddleware)
# https_only derives from app_url rather than a separate flag -- app_url
# already is the documented dev/prod signal ("http://127.0.0.1:8765" for
# local dev, "https://your-host" once real TLS is in front of the app), so
# reusing it here means there's nothing new to keep in sync. This only reads
# the env-configured Settings.app_url (checked once at startup), not the
# DB-backed runtime_config.app_url() an admin can edit from Settings -> ระบบ
# -- flipping this needs a container restart either way, so there's no
# benefit to a live-editable source, and reading the DB here would add a
# startup-time DB dependency to a decision that's really just deployment
# config.
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.session_secret,
    https_only=settings.app_url.startswith("https://"),
    same_site="strict",
)
app.add_middleware(SecurityHeadersMiddleware)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

_error_templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

_ERROR_COPY = {
    404: ("ไม่พบหน้าที่ต้องการ",
          "หน้านี้ไม่มีอยู่ หรือถูกย้ายไปแล้ว — ลองกลับไปที่หน้าหลัก"),
    403: ("ไม่มีสิทธิ์เข้าถึง",
          "บัญชีของท่านไม่มีสิทธิ์เข้าถึงหน้านี้ ติดต่อแอดมินถ้าคิดว่าเป็นความผิดพลาด"),
    401: ("กรุณาเข้าสู่ระบบ",
          "ต้องเข้าสู่ระบบก่อนถึงจะดูหน้านี้ได้"),
    405: ("วิธีการเรียกไม่ถูกต้อง",
          "request method นี้ไม่รองรับสำหรับหน้านี้"),
    500: ("ระบบขัดข้องชั่วคราว",
          "เกิดข้อผิดพลาดที่ฝั่งระบบ — ทีม IT ได้รับการแจ้งเตือนแล้ว ลองอีกครั้งภายหลัง"),
}


def _render_error(request: Request, code: int, detail: str | None = None):
    title, message = _ERROR_COPY.get(
        code, ("เกิดข้อผิดพลาด", "request ของท่านไม่สามารถดำเนินการได้")
    )
    ctx_user = request.session.get("user") if hasattr(request, "session") else None
    # Error pages extend base.html, which now references `brand` for the app
    # name/logo. Provide a static default here (env name, no logo/styling)
    # rather than reading the DB -- an error page (especially a 500) must not
    # depend on a working DB session to render.
    brand = {"name": settings.app_name, "font": "'Sarabun', sans-serif",
             "color": "", "color2": "", "effect": "none", "size": "",
             "bold": False, "underline": False, "italic": False,
             "has_logo": False, "has_font": False, "logo_ver": "0",
             "font_ver": "0", "font_format": ""}
    return _error_templates.TemplateResponse(
        "error.html",
        {
            "request": request,
            "app_name": settings.app_name,
            "brand": brand,
            "static_v": "1",
            "user": ctx_user,
            "code": code,
            "title": title,
            "message": message,
            "detail": detail,
            "now": datetime.utcnow(),
        },
        status_code=code,
    )


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    # /exec and /api stay JSON-shaped (collector/API clients don't want HTML).
    path = request.url.path
    if path.startswith("/exec") or path.startswith("/api"):
        return PlainTextResponse(
            f"{exc.status_code}: {exc.detail or ''}".strip(),
            status_code=exc.status_code,
        )
    return _render_error(request, exc.status_code,
                         detail=str(exc.detail) if exc.detail else None)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logging.getLogger("uvicorn.error").exception(
        "Unhandled exception on %s %s", request.method, request.url.path,
    )
    path = request.url.path
    if path.startswith("/exec") or path.startswith("/api"):
        return PlainTextResponse("500: internal server error", status_code=500)
    # Don't leak stack traces to logged-in admins; the app log has them.
    return _render_error(request, 500)


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True, "app": settings.app_name}


@app.get("/robots.txt", response_class=PlainTextResponse)
def robots():
    """Internal tool — disallow indexing by any crawler. Even on a
    reverse-proxied URL this prevents accidental Google leakage."""
    return "User-agent: *\nDisallow: /\n"


app.include_router(auth_api.router)
app.include_router(legacy.router)
app.include_router(endpoint.router)
app.include_router(stock.router)
app.include_router(web.router)
