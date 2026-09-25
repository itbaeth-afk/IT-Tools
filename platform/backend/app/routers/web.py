"""Web dashboard (Jinja2 + Bootstrap). Session-protected by AuthGuard."""
from __future__ import annotations

import gzip
import io
import json
import logging
import os
import re
import secrets
import subprocess
from collections import OrderedDict
import urllib.parse
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable

import openpyxl
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.utils import get_column_letter
from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import case, func, or_, text
from sqlalchemy.orm import Session

from .. import ai_providers, assignment, endpoint_control, knowledge, print_templates, runtime_config, telegram_bot
from ..auth import (
    authenticate,
    authenticate_recovery_code,
    authenticate_totp,
    consume_password_reset_token,
    create_login_qr_token,
    create_password_reset_token,
    format_recovery_code,
    generate_recovery_codes,
    generate_totp_secret,
    hash_password,
    resolve_login_qr_token,
    totp_provisioning_uri,
    validate_password_strength,
    verify_password,
    verify_totp_code,
)
from ..config import get_settings
from ..database import get_db
from ..email_sender import send_password_reset_email, smtp_configured
from ..models import (
    MIN_PASSWORD_LENGTH,
    Antivirus,
    AuthAttempt,
    Notification,
    WebNotificationKind,
    AssignmentMode,
    Asset,
    AssetEventType,
    AssetHistory,
    AssetStatus,
    AssetType,
    AssetTypeOption,
    Branch,
    Consumable,
    ConsumableCategory,
    ConsumableIssue,
    Department,
    Employee,
    Branding,
    EndpointLogExport,
    EndpointLogExportStatus,
    EventType,
    KnowledgeImportBatch,
    KnowledgeSource,
    NotificationOutbox,
    Priority,
    PrintTemplate,
    PrintTemplateField,
    PrintTemplateSourceType,
    Role,
    Setting,
    Ticket,
    TicketCategory,
    TicketEvent,
    TicketKnowledge,
    TicketKnowledgeFeedback,
    TicketResolutionLog,
    TicketResolutionLogRevision,
    TicketResult,
    TicketResultOption,
    TicketStatus,
    TicketTopic,
    User,
    UserRole,
)
from ..util import asset_snapshot, gen_ticket_code, log_asset_changes, parse_date

router = APIRouter()
settings = get_settings()

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

# Cache-buster for /static/app.css. Cloudflare (and browsers) cache .css
# aggressively, so a CSS change (e.g. new .brand-fx-* effect classes) can be
# invisible until the old file expires. Appending ?v=<mtime> makes each
# deploy a new URL, forcing a fresh fetch. mtime = image build time, which
# changes on every `up -d --build`.
_APP_CSS = Path(__file__).resolve().parent.parent / "static" / "app.css"
try:
    STATIC_VERSION = str(int(_APP_CSS.stat().st_mtime))
except OSError:
    STATIC_VERSION = "1"

# --- helpers ---------------------------------------------------------------
def ctx(request: Request, db: Session | None = None, **extra) -> dict:
    """Common template context.

    Pass `db` when the surface needs topbar data (bell badge + user menu
    info). Pages rendered to unauthenticated users (login, forgot, reset)
    don't need it.
    """
    user_id = request.session.get("user_id")
    # Branding (name + font/colour/effect + logo) is DB-backed and read here
    # so it applies on every surface, including the guest pages (login, QR)
    # that pass `db`. When no db is available (rare -- an error page before a
    # session), fall back to the env default name with no custom styling.
    if db is not None:
        brand = runtime_config.brand_bundle(db)
    else:
        brand = {"name": settings.app_name, "font": runtime_config.DEFAULT_BRAND_FONT,
                 "color": "", "color2": "", "effect": "none", "size": "",
                 "bold": False, "underline": False, "italic": False,
                 "has_logo": False, "has_font": False, "logo_ver": "0",
                 "font_ver": "0", "font_format": ""}
    base = {
        "request": request,
        "app_name": brand["name"],
        "brand": brand,
        "static_v": STATIC_VERSION,
        "user": request.session.get("user"),
        "user_id": user_id,
        "employee_session": bool(request.session.get("employee_session")),
        "employee_name": request.session.get("employee_name"),
        "user_role": request.session.get("role"),
        "is_supervisor": request.session.get("role") == UserRole.SUPERVISOR,
        "now": datetime.now(),
        # Enabled asset types only -- the picker used when creating/editing
        # an asset (asset_form.html). Falls back to the old hardcoded 8 when
        # no db is available (guest pages never actually render this).
        # /assets' own filter dropdown wants the FULL list (including
        # disabled types, so old assets stay filterable) -- that's computed
        # per-route (assets_list()), not here, same split as
        # branches/active_branches.
        "ASSET_TYPES": (
            [t.name for t in db.query(AssetTypeOption)
             .filter(AssetTypeOption.enabled == True)
             .order_by(AssetTypeOption.sort_order, AssetTypeOption.name).all()]
            if db is not None else list(AssetType.ALL)
        ),
        "ASSET_STATUSES": AssetStatus.ALL,
        "TICKET_STATUSES": TicketStatus.ALL,
        "TICKET_OPEN_STATES": TicketStatus.OPEN_STATES,
        "TICKET_CATEGORIES": TicketCategory.ALL,
        # Was rendered raw ("network"/"hardware"/"software"/"other") in the
        # topics table + both topic modals' category <select> on
        # /settings?tab=topics -- a known, previously-flagged-but-deferred
        # raw-enum-in-the-UI gap (see CLAUDE.md's own "Priority" section),
        # now fixed alongside the other raw-enum leaks /impeccable critique
        # found. Reuses the exact same dict report_tickets()/
        # report_tickets_export() already build their own category labels
        # from, so there's only ever one place this mapping is declared.
        "TICKET_CATEGORY_LABELS": _TICKET_CATEGORY_LABELS,
        "PRIORITIES": Priority.ALL,
        "PRIORITY_LABELS": Priority.LABELS,
        "ROLES": Role.ALL,
        "ROLE_LABELS": UserRole.LABELS,
        # Thai labels for the 3 ticket statuses
        "STATUS_LABELS": {
            "stalled": "งานค้าง",
            "working": "กำลังดำเนินการ",
            "done":    "เสร็จแล้ว",
        },
        # Thai labels for TicketEvent.type (models.py's EventType) -- was
        # rendered raw ("created"/"status_changed"/"comment"/etc.) on the
        # "ประวัติ" timeline (ticket_detail.html) and dashboard's "กิจกรรม
        # ล่าสุด" feed (dashboard.html), a real raw-enum-in-the-UI leak
        # flagged by /impeccable critique. .get(e.type, e.type) still falls
        # back to the raw value for any future EventType this map hasn't
        # caught up to yet, same defensive pattern STATUS_LABELS/
        # PRIORITY_LABELS already use everywhere else.
        "EVENT_TYPE_LABELS": {
            "created": "สร้างใบงาน",
            "assigned": "มอบหมายงาน",
            "claimed": "รับงาน",
            "reassigned": "เปลี่ยนผู้รับผิดชอบ",
            "status_changed": "เปลี่ยนสถานะ",
            "comment": "บันทึกของเจ้าหน้าที่",
            "verifier_changed": "เปลี่ยนผู้ตรวจสอบ",
        },
        # Topbar payload — defaults when no db / no auth
        "topbar": None,
    }
    if db is not None and user_id:
        me = db.get(User, user_id)
        if me:
            unread = (db.query(func.count(Notification.id))
                      .filter(Notification.user_id == user_id,
                              Notification.read_at.is_(None))
                      .scalar()) or 0
            recent = (db.query(Notification)
                      .filter(Notification.user_id == user_id)
                      .order_by(Notification.created_at.desc())
                      .limit(8).all())
            # "รับงาน" quick-claim button on a bell row: only for
            # notifications linking to a ticket that's *still* unclaimed
            # right now (stalled, no assignee) -- Notification.link is a
            # static string frozen at send time (e.g. a pool broadcast to
            # every admin), so this re-checks live ticket state rather
            # than assuming the notification's original meaning still
            # holds (someone else may have already claimed it).
            link_ticket_ids = {}
            for n in recent:
                if n.link and n.link.startswith("/tickets/"):
                    tail = n.link.split("?", 1)[0].rsplit("/", 1)[-1]
                    if tail.isdigit():
                        link_ticket_ids[n.id] = int(tail)
            claimable: dict[int, int] = {}
            if link_ticket_ids:
                stalled_ids = {
                    tid for (tid,) in db.query(Ticket.id).filter(
                        Ticket.id.in_(link_ticket_ids.values()),
                        Ticket.status == TicketStatus.STALLED,
                        Ticket.assigned_user_id.is_(None),
                    ).all()
                }
                claimable = {nid: tid for nid, tid in link_ticket_ids.items()
                            if tid in stalled_ids}
            base["topbar"] = {
                "me": me,
                "unread_count": int(unread),
                "recent": recent,
                "claimable": claimable,   # {Notification.id: Ticket.id}
            }
        # Badge on the Assets nav for PENDING items waiting for admin approval.
        # Cheap COUNT — index on Asset.status keeps this <1ms even at 10k+.
        pending_count = (db.query(func.count(Asset.id))
                         .filter(Asset.status == AssetStatus.PENDING)
                         .scalar()) or 0
        base["pending_asset_count"] = int(pending_count)
    base.update(extra)
    return base


def require_supervisor(request: Request, db: Session) -> User:
    """Dependency-style guard for supervisor-only routes. Raises 403 (which
    our error handler renders as the branded error page) when the current
    user isn't a supervisor. Returns the User row on success.
    """
    uid = request.session.get("user_id")
    me = db.get(User, uid) if uid else None
    if not me or me.role != UserRole.SUPERVISOR:
        from fastapi import HTTPException
        raise HTTPException(status_code=403,
                            detail="หน้านี้สำหรับหัวหน้าเท่านั้น")
    return me


def _can_transfer_tickets(me: User | None) -> bool:
    """Manual "มอบหมาย" (reassign to someone else) is หัวหน้า-only by
    default, but a supervisor can broaden it to a specific admin via the
    ใช้งานบัญชี-style toggle on /settings?tab=staff -- see CLAUDE.md
    "Ticket transfer + timeline-visibility permissions". Self-claim
    (/tickets/{id}/claim) is unaffected either way."""
    return bool(me) and (me.role == UserRole.SUPERVISOR or me.can_transfer_tickets)


def _can_view_timeline(me: User | None) -> bool:
    """See CLAUDE.md "Ticket transfer + timeline-visibility permissions" --
    gates the ticket detail page's "ประวัติ" history card. Defaults True on
    the User column itself so every existing account keeps seeing it
    unchanged; a supervisor can later uncheck it for a specific admin."""
    return bool(me) and (me.role == UserRole.SUPERVISOR or me.can_view_timeline)


def _resolve_ticket_verifier(db: Session, ticket: Ticket) -> User | None:
    """Which User's name/signature prints as "ผู้ตรวจสอบ" -- the org-wide
    KEY_VERIFIER_SIGNATURE_USER_ID default (the "ใช้ลายเซ็น ผู้ตรวจสอบ"
    toggle on /settings?tab=staff) UNLESS this specific ticket has an
    explicit per-ticket override (Ticket.verified_by_user_id, set only by
    a Manager clicking "ตั้งผู้ตรวจสอบเป็นตัวเอง" on ticket_detail.html --
    ticket_resolve() itself never touches this). Both the printed name
    and the printed signature are always resolved through this one
    function, so they can never disagree -- see CLAUDE.md "'ผู้ตรวจสอบ' --
    org-wide default + per-ticket override"."""
    if ticket.verified_by_user_id:
        user = db.get(User, ticket.verified_by_user_id)
        if user:
            return user
    verifier_id = runtime_config.verifier_signature_user_id(db)
    return db.get(User, verifier_id) if verifier_id else None


def flash(url: str, msg: str, kind: str = "success", open_modal: str | None = None) -> RedirectResponse:
    """`open_modal` re-opens a specific modal on the page this redirects to
    (matched against that modal's `id` -- see `form_error()` below for the
    validation-error version of this same mechanism). Pass it whenever the
    action that triggered this flash was itself submitted from inside a
    modal, so a save/toggle click never silently closes it -- only an
    explicit close (X / ปิด) should."""
    sep = "&" if "?" in url else "?"
    qs = f"msg={msg}&kind={kind}"
    if open_modal:
        qs += f"&open_modal={open_modal}"
    return RedirectResponse(f"{url}{sep}{qs}", status_code=303)


def form_error(
    request: Request, db: Session, template: str, page_ctx: dict,
    *, open_modal: str,
    errors: dict[str, str] | None = None,
    values: dict | None = None,
    warning: str | None = None,
    status_code: int = 400,
) -> HTMLResponse:
    """Re-render a page with a specific modal reopened and its bad fields
    marked, instead of the old flash()-redirect (which closed the modal and
    lost whatever the admin had typed). `open_modal` must match the modal's
    `id` attribute exactly -- templates guard every `is-invalid`/value-refill
    check on `open_modal == '<that modal's id>'` so errors from one modal
    never bleed into another that happens to share a field name (e.g. every
    per-row edit modal has a `name` field).

    `warning` is for the allow-duplicates-but-confirm flow: renders as a
    dismissible-free alert with a "confirm anyway" submit button that
    resubmits the same form with `confirm_duplicate=1` added.
    """
    ctx_extra = dict(page_ctx)
    ctx_extra["open_modal"] = open_modal
    ctx_extra["form_errors"] = errors or {}
    ctx_extra["form_values"] = values or {}
    ctx_extra["form_warning"] = warning
    return templates.TemplateResponse(
        template, ctx(request, db, **ctx_extra), status_code=status_code,
    )


# === Pagination helper ====================================================
# Avoids an explicit count() (works for grouped queries) by fetching
# `per_page + 1` items. If we got the extra item there's a next page.
def _nulls_last(col, direction: str = "asc"):
    """Portable NULLS LAST. MySQL has no NULLS LAST clause (it's Postgres-only
    syntax and 500s with a 1064), so lead the sort with `col IS NULL` — 0 for
    present, 1 for missing — which puts nulls last on both MySQL and
    PostgreSQL. Returns a tuple to splat into order_by()."""
    ordered = col.desc() if direction == "desc" else col.asc()
    return (col.is_(None), ordered)


def _elapsed_seconds_expr(db: Session, start_col, end_col):
    """Portable `end_col - start_col` in seconds. MySQL has no interval
    subtraction on DATETIME columns (needs TIMESTAMPDIFF); Postgres has no
    TIMESTAMPDIFF function (needs EXTRACT(EPOCH FROM ...) on an interval), so
    this branches on the live dialect rather than picking one syntax.
    SQLite (dev only, never production -- see CLAUDE.md "Database dialect
    support") has neither; `julianday()` gives a fractional day count for
    any datetime, so the difference times 86400 is seconds. Previously
    missing entirely, which silently 500'd every SQLite-backed MTTR query
    (`/reports/tickets`, the dashboard) -- found while writing a real
    end-to-end test for the report page, not from a bug report."""
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        return func.extract("epoch", end_col - start_col)
    if dialect == "sqlite":
        return (func.julianday(end_col) - func.julianday(start_col)) * 86400.0
    return func.timestampdiff(text("SECOND"), start_col, end_col)


def paginate(query, page: int, per_page: int = 50):
    page = max(int(page or 1), 1)
    items = query.limit(per_page + 1).offset((page - 1) * per_page).all()
    has_next = len(items) > per_page
    items = items[:per_page]
    return items, {
        "page": page, "per_page": per_page,
        "has_prev": page > 1, "has_next": has_next,
        "prev_page": page - 1, "next_page": page + 1,
        "showing_count": len(items),
        "start_idx": (page - 1) * per_page + 1 if items else 0,
        "end_idx": (page - 1) * per_page + len(items),
    }


def build_query_string(filters: dict, extra: dict | None = None) -> str:
    """Re-encode current filter params with optional overrides — used so
    pagination links keep the current filter state."""
    merged = {k: v for k, v in (filters or {}).items() if v not in (None, "")}
    if extra:
        merged.update({k: v for k, v in extra.items() if v not in (None, "")})
    return ("?" + "&".join(f"{k}={v}" for k, v in merged.items())) if merged else ""


# --- login -----------------------------------------------------------------
def _client_signals(request: Request) -> tuple[str, str]:
    """Best-effort IP + user-agent for the auth audit trail."""
    fwd = request.headers.get("x-forwarded-for") or ""
    ip = fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else "")
    ua = (request.headers.get("user-agent") or "")[:300]
    return ip, ua


def _grant_full_session(request: Request, user: User, must_change: bool) -> None:
    """Promote a half-session (or fresh login) to a full authenticated session."""
    request.session["user"] = user.username
    request.session["user_id"] = user.id
    request.session["role"] = user.role
    request.session["must_change_password"] = bool(must_change)
    request.session["last_activity"] = datetime.utcnow().isoformat()
    request.session.pop("totp_pending", None)
    request.session.pop("totp_user_id", None)


def _grant_staff_session(request: Request, db: Session, user: User) -> RedirectResponse:
    """A Staff account (UserRole.STAFF) is a password-login alternative to
    the QR "Smart Login" flow -- same restricted session shape
    (employee_session), same single-page allow-list in AuthGuardMiddleware,
    same logout-after-submit behavior in ticket_new_submit(). Never gets a
    full dashboard session, must_change_password, or a TOTP challenge --
    those all belong to the real admin/supervisor session this deliberately
    never grants."""
    emp = db.get(Employee, user.employee_id) if user.employee_id else None
    request.session["employee_session"] = True
    request.session["employee_id"] = user.employee_id
    request.session["employee_name"] = emp.name if emp else (user.full_name or user.username)
    request.session["login_via"] = "staff"
    return RedirectResponse("/tickets/new", status_code=303)


def _employee_login_path(request: Request) -> str:
    """Where to send an employee_session back to once it ends (row deleted,
    or a successful ticket submit) -- a Staff (password) login goes back to
    /login, a QR "Smart Login" session goes back to /login-qr. Must be read
    BEFORE request.session.clear()."""
    return "/login" if request.session.get("login_via") == "staff" else "/login-qr"


@router.get("/login", response_class=HTMLResponse)
def login_form(request: Request, db: Session = Depends(get_db)):
    if request.session.get("user"):
        return RedirectResponse("/", status_code=303)
    if request.session.get("totp_pending"):
        return RedirectResponse("/totp-challenge", status_code=303)
    return templates.TemplateResponse("login.html", ctx(request, db))


@router.post("/login")
def login_submit(
    request: Request,
    db: Session = Depends(get_db),
    username: str = Form(...),
    password: str = Form(...),
):
    ip, ua = _client_signals(request)
    result = authenticate(db, username, password, ip=ip, user_agent=ua)
    if not result.user:
        return templates.TemplateResponse(
            "login.html", ctx(request, db, error=result.error),
            status_code=401,
        )
    if result.user.role == UserRole.STAFF:
        # Never a full session, never 2FA -- see _grant_staff_session()'s
        # own doc comment. A staff account with no (or a deleted) linked
        # employee can't actually reach anything past /tickets/new, so
        # refuse it here with an actionable message instead of granting a
        # session that immediately dead-ends.
        if not result.user.employee_id or not db.get(Employee, result.user.employee_id):
            return templates.TemplateResponse(
                "login.html",
                ctx(request, db, error="บัญชีนี้ยังไม่ได้ผูกกับพนักงาน กรุณาติดต่อผู้ดูแลระบบ"),
                status_code=401,
            )
        return _grant_staff_session(request, db, result.user)
    if result.totp_required:
        # Park the user in a half-session and require the second factor.
        request.session["totp_pending"] = True
        request.session["totp_user_id"] = result.user.id
        return RedirectResponse("/totp-challenge", status_code=303)
    _grant_full_session(request, result.user, result.must_change_password)
    if result.must_change_password:
        return RedirectResponse("/change-password", status_code=303)
    return RedirectResponse("/", status_code=303)


@router.get("/login-qr", response_class=HTMLResponse)
def login_qr_form(request: Request, db: Session = Depends(get_db)):
    """"Smart Login" -- lets an employee scan a QR with their phone to
    reach the ticket-creation page without ever typing a username/
    password. Deliberately employee-only (see CLAUDE.md "Employee
    self-service login (QR)") -- an admin/supervisor account scanning
    this same code is never logged in this way, only told to use the
    normal password+2FA form instead."""
    if request.session.get("user"):
        return RedirectResponse("/", status_code=303)
    if request.session.get("employee_session"):
        return RedirectResponse("/tickets/new", status_code=303)
    bot_username = runtime_config.telegram_bot_username(db)
    if not bot_username:
        return templates.TemplateResponse(
            "login_qr.html",
            ctx(request, not_configured=True),
        )
    raw_token = create_login_qr_token(db)
    db.commit()
    deep_link = f"https://t.me/{bot_username}?start={raw_token}"
    import io
    import segno
    buf = io.BytesIO()
    segno.make(deep_link, error="m").save(buf, kind="svg", scale=5, border=2, dark="#0f172a")
    qr_svg = buf.getvalue().decode("utf-8")
    return templates.TemplateResponse(
        "login_qr.html",
        ctx(request, not_configured=False, qr_svg=qr_svg, token=raw_token,
            deep_link=deep_link),
    )


@router.get("/login-qr/status")
def login_qr_status(request: Request, db: Session = Depends(get_db), token: str = ""):
    """Polled every ~2s by login_qr.html while the QR is on screen. Never
    raises/404s on a bad token -- an expired or already-used token just
    reads as {"status": "expired"} so the frontend can offer a fresh QR."""
    row = resolve_login_qr_token(db, token)
    if not row or row.consumed_at:
        return {"status": "expired"}
    if row.expires_at <= datetime.utcnow():
        return {"status": "expired"}
    if not row.confirmed_at:
        return {"status": "pending"}

    chat_id = row.confirmed_chat_id
    admin = db.query(User).filter(User.telegram_chat_id == chat_id, User.is_active == True).first()  # noqa: E712
    if admin:
        # Deliberately not logged in via this path -- see the module
        # docstring on LoginQrToken. Left unconsumed; it just expires
        # naturally in a few minutes like any other unused token.
        return {"status": "admin"}

    emp = (db.query(Employee)
           .filter(Employee.telegram_chat_id == chat_id, Employee.is_active == True)
           .first())
    if not emp:
        return {"status": "unregistered"}

    row.consumed_at = datetime.utcnow()
    db.commit()
    request.session["employee_session"] = True
    request.session["employee_id"] = emp.id
    request.session["employee_name"] = emp.name
    request.session["login_via"] = "qr"
    return {"status": "ok", "redirect": "/tickets/new"}


@router.get("/totp-challenge", response_class=HTMLResponse)
def totp_challenge_form(request: Request, db: Session = Depends(get_db)):
    if not request.session.get("totp_pending"):
        return RedirectResponse("/login", status_code=303)
    return templates.TemplateResponse("totp_challenge.html", ctx(request, db))


@router.post("/totp-challenge")
def totp_challenge_submit(
    request: Request,
    db: Session = Depends(get_db),
    code: str = Form(...),
):
    if not request.session.get("totp_pending"):
        return RedirectResponse("/login", status_code=303)
    user_id = request.session.get("totp_user_id")
    user = db.get(User, user_id) if user_id else None
    if not user:
        request.session.clear()
        return RedirectResponse("/login", status_code=303)
    ip, ua = _client_signals(request)
    # Try a recovery code first -- for someone who's lost their
    # authenticator device. A non-match falls through to the normal
    # 6-digit check below rather than failing outright here, so a
    # mistyped/reused recovery code still gets the usual lockout counting.
    result = authenticate_recovery_code(db, user, code, ip=ip, user_agent=ua)
    if result is None:
        result = authenticate_totp(db, user, code, ip=ip, user_agent=ua)
    if not result.user:
        # Wrong code -> stay on the challenge, generic message. authenticate_totp
        # already bumped failed_attempts; if it triggered a lockout the session
        # is now stale and the next try will be caught by authenticate() too.
        return templates.TemplateResponse(
            "totp_challenge.html",
            ctx(request, db, error=result.error),
            status_code=401,
        )
    _grant_full_session(request, result.user, result.must_change_password)
    if result.must_change_password:
        return RedirectResponse("/change-password", status_code=303)
    if result.recovery_codes_remaining is not None:
        return flash(
            "/",
            f"เข้าสู่ระบบด้วยรหัสสำรอง เหลืออีก {result.recovery_codes_remaining} ชุด "
            "แนะนำให้สร้างชุดใหม่ที่หน้ายืนยันตัวตน 2 ขั้น",
            "warning",
        )
    return RedirectResponse("/", status_code=303)


@router.get("/logout")
def logout(request: Request):
    was_employee = bool(request.session.get("employee_session"))
    request.session.clear()
    return RedirectResponse("/login-qr" if was_employee else "/login", status_code=303)


# --- forgot password -------------------------------------------------------
# Self-service password reset by email. Web-only by design -- the .exe
# collector never enters this flow (it doesn't use passwords directly).
@router.get("/forgot-password", response_class=HTMLResponse)
def forgot_password_form(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse(
        "forgot_password.html",
        ctx(request, db, smtp_ok=smtp_configured(db)),
    )


@router.post("/forgot-password")
def forgot_password_submit(
    request: Request,
    db: Session = Depends(get_db),
    identifier: str = Form(...),       # username OR email
):
    """Look the user up by username or email. We always return the same
    generic "sent" message regardless of whether the account exists, so
    an attacker can't enumerate emails / usernames.
    """
    ident = (identifier or "").strip()
    if smtp_configured(db) and ident:
        # Match by username OR (case-insensitive) email - we don't store
        # an email column on User yet, so use Employee.email as the
        # bridge: find Employee by email -> then User by matching name.
        # If we wire up User.email later this gets simpler.
        user = (db.query(User)
                .filter(User.username == ident, User.is_active.is_(True))
                .first())
        if not user:
            # Try matching the identifier against an Employee email and
            # then finding a User with the same username as that employee.
            emp = (db.query(Employee)
                   .filter(func.lower(Employee.email) == ident.lower())
                   .first())
            if emp:
                user = (db.query(User)
                        .filter(User.username == emp.name, User.is_active.is_(True))
                        .first())
        if user:
            raw = create_password_reset_token(db, user)
            db.commit()
            base = runtime_config.app_url(db).rstrip("/")
            reset_url = f"{base}/reset-password?token={raw}"
            target_email = ident if "@" in ident else None
            if not target_email:
                # find an associated Employee email
                emp = (db.query(Employee)
                       .filter(func.lower(Employee.name) == user.username.lower())
                       .first())
                target_email = emp.email if emp else None
            if target_email:
                send_password_reset_email(
                    db, target_email, user.full_name or user.username,
                    reset_url, settings.reset_token_minutes,
                )
    msg = (
        "ถ้าบัญชีมีอยู่จริง ระบบส่งลิงก์รีเซ็ตไปทางอีเมลแล้ว — ตรวจสอบกล่องจดหมาย "
        "(ลิงก์มีอายุ {} นาที)".format(settings.reset_token_minutes)
        if smtp_configured(db) else
        "ระบบส่งอีเมลยังไม่ได้ตั้งค่า — ติดต่อแอดมินเพื่อรีเซ็ตรหัสผ่าน"
    )
    return templates.TemplateResponse(
        "forgot_password.html",
        ctx(request, db, smtp_ok=smtp_configured(db), notice=msg),
    )


@router.get("/reset-password", response_class=HTMLResponse)
def reset_password_form(request: Request, token: str = "",
                        db: Session = Depends(get_db)):
    # Peek without consuming: just verify the token is valid; consumption
    # happens on POST so the user can see the form before committing.
    valid = False
    if token:
        # cheap, non-consuming check by hash
        from ..auth import _hash_token  # internal helper
        from ..models import PasswordResetToken
        t = (db.query(PasswordResetToken)
             .filter(PasswordResetToken.token_hash == _hash_token(token))
             .first())
        valid = bool(t and t.used_at is None
                     and t.expires_at > datetime.utcnow())
    return templates.TemplateResponse(
        "reset_password.html",
        ctx(request, db, token=token, valid=valid,
            MIN_PASSWORD_LENGTH=settings.min_password_length),
    )


@router.post("/reset-password")
def reset_password_submit(
    request: Request,
    db: Session = Depends(get_db),
    token: str = Form(...),
    new_password: str = Form(...),
    confirm_password: str = Form(...),
):
    if new_password != confirm_password:
        return templates.TemplateResponse(
            "reset_password.html",
            ctx(request, db, token=token, valid=True,
                error="รหัสผ่านใหม่กับยืนยันไม่ตรงกัน",
                MIN_PASSWORD_LENGTH=settings.min_password_length),
            status_code=400,
        )
    strength_err = validate_password_strength(new_password)
    if strength_err:
        return templates.TemplateResponse(
            "reset_password.html",
            ctx(request, db, token=token, valid=True, error=strength_err,
                MIN_PASSWORD_LENGTH=settings.min_password_length),
            status_code=400,
        )
    user = consume_password_reset_token(db, token)
    if not user:
        return templates.TemplateResponse(
            "reset_password.html",
            ctx(request, db, token=token, valid=False,
                error="ลิงก์รีเซ็ตหมดอายุหรือเคยใช้แล้ว — ขอลิงก์ใหม่",
                MIN_PASSWORD_LENGTH=settings.min_password_length),
            status_code=400,
        )
    user.password_hash = hash_password(new_password)
    user.must_change_password = False
    user.is_locked = False
    user.locked_until = None
    user.failed_attempts = 0
    db.commit()
    return RedirectResponse(
        "/login?msg=ตั้งรหัสผ่านใหม่เรียบร้อย — เข้าสู่ระบบได้เลย&kind=success",
        status_code=303,
    )


# --- change password (self-service + post-reset forced flow) ---------------
@router.get("/change-password", response_class=HTMLResponse)
def change_password_form(request: Request, db: Session = Depends(get_db)):
    forced = bool(request.session.get("must_change_password"))
    return templates.TemplateResponse(
        "change_password.html",
        ctx(request, db, forced=forced,
            MIN_PASSWORD_LENGTH=settings.min_password_length),
    )


@router.post("/change-password")
def change_password_submit(
    request: Request,
    db: Session = Depends(get_db),
    current_password: str = Form(""),
    new_password: str = Form(...),
    confirm_password: str = Form(...),
):
    user_id = request.session.get("user_id")
    user = db.get(User, user_id) if user_id else None
    forced = bool(request.session.get("must_change_password"))

    def render_error(msg: str):
        return templates.TemplateResponse(
            "change_password.html",
            ctx(request, db, forced=forced, error=msg,
                MIN_PASSWORD_LENGTH=settings.min_password_length),
            status_code=400,
        )

    if not user:
        return RedirectResponse("/login", status_code=303)
    # The mandatory first-login change skips the current-password check --
    # the user just proved they know it by logging in with the temporary
    # one, and re-asking it here is friction with no security benefit.
    # A voluntary change (not forced) still requires it as re-auth.
    if not forced and not verify_password(current_password, user.password_hash):
        return render_error("รหัสผ่านปัจจุบันไม่ถูกต้อง")
    if new_password != confirm_password:
        return render_error("รหัสผ่านใหม่กับยืนยันไม่ตรงกัน")
    strength_err = validate_password_strength(new_password, user.username)
    if strength_err:
        return render_error(strength_err)
    if verify_password(new_password, user.password_hash):
        return render_error("รหัสผ่านใหม่ต้องไม่เหมือนของเดิม")

    user.password_hash = hash_password(new_password)
    user.must_change_password = False
    db.commit()
    request.session["must_change_password"] = False
    return RedirectResponse("/?msg=เปลี่ยนรหัสผ่านเรียบร้อย&kind=success", status_code=303)


# --- TOTP (Google Authenticator) self-service ------------------------------
# Web-only by design. The .exe collector path (Phase B, when it lands) will
# NOT prompt for TOTP -- per product decision the second factor is the web
# operator's responsibility, the .exe just trusts its IT-staff login.
@router.get("/totp-setup", response_class=HTMLResponse)
def totp_setup_form(request: Request, db: Session = Depends(get_db)):
    user = db.get(User, request.session.get("user_id"))
    if not user:
        return RedirectResponse("/login", status_code=303)

    if user.totp_enabled:
        # Already on -- show the disable card instead.
        return templates.TemplateResponse(
            "totp_setup.html",
            ctx(request, db, already_enabled=True),
        )

    # Issue a fresh provisional secret each visit. The secret is only
    # committed once the user proves they can read the code from their
    # authenticator app (POST below).
    secret = generate_totp_secret()
    request.session["totp_setup_secret"] = secret
    uri = totp_provisioning_uri(
        secret, user.username,
        issuer=settings.app_name,
    )
    # Render the QR as inline SVG (no external request, no file write).
    import segno
    import io
    buf = io.BytesIO()
    segno.make(uri, error="m").save(buf, kind="svg",
                                    scale=5, border=2, dark="#0f172a")
    qr_svg = buf.getvalue().decode("utf-8")
    return templates.TemplateResponse(
        "totp_setup.html",
        ctx(request, db, already_enabled=False,
            secret=secret, qr_svg=qr_svg, uri=uri),
    )


@router.post("/totp-setup")
def totp_setup_submit(
    request: Request,
    db: Session = Depends(get_db),
    code: str = Form(...),
):
    user = db.get(User, request.session.get("user_id"))
    secret = request.session.get("totp_setup_secret")
    if not user or not secret:
        return RedirectResponse("/totp-setup", status_code=303)
    if not verify_totp_code(secret, code):
        return templates.TemplateResponse(
            "totp_setup.html",
            ctx(request, db, already_enabled=False, secret=secret,
                # re-render the QR
                qr_svg=_qr_svg_for(secret, user.username),
                uri=totp_provisioning_uri(secret, user.username, settings.app_name),
                error="รหัสไม่ถูกต้อง — ลองอีกครั้งจากแอป Authenticator"),
            status_code=400,
        )
    user.totp_secret = secret
    user.totp_enabled = True
    raw_codes = generate_recovery_codes(db, user)
    db.commit()
    request.session.pop("totp_setup_secret", None)
    # Render directly (not a redirect) -- the raw codes only ever exist in
    # this one response; a redirect can't carry them safely and the DB now
    # only holds their hash. See totp_setup.html's recovery_codes branch.
    return templates.TemplateResponse(
        "totp_setup.html",
        ctx(request, db, already_enabled=True,
            recovery_codes=[format_recovery_code(c) for c in raw_codes]),
    )


@router.post("/totp-setup/recovery-codes/regenerate")
def totp_recovery_codes_regenerate(
    request: Request, db: Session = Depends(get_db),
    password: str = Form(...),
):
    """Self-service: replace this user's recovery codes with a fresh set
    (e.g. after using several, or suspecting the old list leaked).
    Requires the account password (re-auth), same reasoning as
    /totp-disable -- a hijacked session shouldn't be able to silently
    invalidate codes the real owner already saved and mint new ones the
    hijacker can read (they're shown once, right here, only to whoever
    is holding this exact request)."""
    user = db.get(User, request.session.get("user_id"))
    if not user:
        return RedirectResponse("/login", status_code=303)
    if not user.totp_enabled:
        return flash("/totp-setup", "ยังไม่ได้เปิดใช้งาน 2FA", "danger")
    if not verify_password(password, user.password_hash):
        return flash("/totp-setup", "รหัสผ่านไม่ถูกต้อง", "danger")
    raw_codes = generate_recovery_codes(db, user)
    db.commit()
    return templates.TemplateResponse(
        "totp_setup.html",
        ctx(request, db, already_enabled=True,
            recovery_codes=[format_recovery_code(c) for c in raw_codes]),
    )


def _qr_svg_for(secret: str, username: str) -> str:
    import io
    import segno
    uri = totp_provisioning_uri(secret, username, settings.app_name)
    buf = io.BytesIO()
    segno.make(uri, error="m").save(buf, kind="svg",
                                    scale=5, border=2, dark="#0f172a")
    return buf.getvalue().decode("utf-8")


@router.post("/totp-disable")
def totp_disable(
    request: Request,
    db: Session = Depends(get_db),
    password: str = Form(...),
):
    """Self-service: turn off TOTP for the current user. Requires the
    account password (re-auth) so a hijacked session can't silently
    weaken security."""
    user = db.get(User, request.session.get("user_id"))
    if not user:
        return RedirectResponse("/login", status_code=303)
    if not verify_password(password, user.password_hash):
        return flash("/totp-setup", "รหัสผ่านไม่ถูกต้อง", "danger")
    user.totp_enabled = False
    user.totp_secret = None
    db.commit()
    return flash("/totp-setup", "ปิด 2FA แล้ว", "success")


# --- audit log view (last 200 attempts) ------------------------------------
@router.get("/settings/audit", response_class=HTMLResponse)
def audit_log_view(request: Request, db: Session = Depends(get_db)):
    rows = (db.query(AuthAttempt)
            .order_by(AuthAttempt.created_at.desc())
            .limit(200).all())
    return templates.TemplateResponse(
        "audit_log.html",
        ctx(request, db, attempts=rows),
    )


# --- /me (self-service for the logged-in user) -----------------------------
@router.post("/me/toggle-available")
def me_toggle_available(request: Request, db: Session = Depends(get_db)):
    """Flip the current user's `is_available` flag. Used by the topbar
    user menu — the operator marks themselves as 'busy' so round-robin
    skips them and the workload bar shows them as unavailable."""
    user = db.get(User, request.session.get("user_id"))
    if user:
        user.is_available = not user.is_available
        db.commit()
    # Bounce back to wherever they came from (Referer) or fall back to /.
    return RedirectResponse(
        request.headers.get("referer") or "/", status_code=303,
    )


# --- Notifications (topbar bell + full list page) --------------------------
@router.get("/notifications", response_class=HTMLResponse)
def notifications_list(request: Request, db: Session = Depends(get_db),
                       page: int = 1):
    uid = request.session.get("user_id")
    query = (db.query(Notification)
             .filter(Notification.user_id == uid)
             .order_by(Notification.created_at.desc()))
    items, pagination = paginate(query, page=page, per_page=50)
    return templates.TemplateResponse(
        "notifications.html",
        ctx(request, db, notifications=items,
            pagination=pagination, page_query=""),
    )


@router.post("/notifications/{notif_id}/read")
def notification_read(notif_id: int, request: Request,
                      db: Session = Depends(get_db)):
    uid = request.session.get("user_id")
    n = db.get(Notification, notif_id)
    if n and n.user_id == uid:
        if not n.read_at:
            n.read_at = datetime.utcnow()
            db.commit()
        if n.link:
            return RedirectResponse(n.link, status_code=303)
    return RedirectResponse("/notifications", status_code=303)


@router.post("/notifications/read-all")
def notifications_read_all(request: Request, db: Session = Depends(get_db)):
    uid = request.session.get("user_id")
    now = datetime.utcnow()
    (db.query(Notification)
       .filter(Notification.user_id == uid,
               Notification.read_at.is_(None))
       .update({"read_at": now}, synchronize_session=False))
    db.commit()
    return RedirectResponse(
        request.headers.get("referer") or "/notifications",
        status_code=303,
    )


# --- System settings (tab=system) ------------------------------------------
# Edit-mode-by-default-OFF: each card is read-only with greyed inputs until
# the user clicks "แก้ไข" (the toggle is JS-side; the server still happily
# accepts any well-formed POST -- the JS gate is the accident-prevention,
# not security). Sensitive fields (token, smtp password) take "" to mean
# "leave unchanged" so admins can edit other fields without re-typing them.

_SYS_FLASH = "/settings?tab=system"


def _sensitive(value: str, current_present: bool) -> str | None:
    """Helper for password-like fields:
        empty submit + value already in DB → keep current value (return None
        to signal 'don't write'). Otherwise return the new value."""
    if value == "" and current_present:
        return None
    return value


@router.post("/system/save-telegram")
def system_save_telegram(
    db: Session = Depends(get_db),
    token: str = Form(""),
    bot_username: str = Form(""),
    apply_now: str = Form(""),
):
    token = (token or "").strip()
    current = runtime_config.telegram_token(db)
    new = _sensitive(token, bool(current))
    if new is not None:
        runtime_config.set_value(db, runtime_config.KEY_TELEGRAM_TOKEN, new)

    cleaned_username = bot_username.strip().lstrip("@")
    # A real Telegram username is always plain ASCII letters/digits/
    # underscore, 5-32 chars -- reject anything else up front (typo,
    # pasted the wrong value, stray emoji from a mobile keyboard) instead
    # of silently saving a value that will only fail later, invisibly,
    # when the QR deep-link is built from it.
    if cleaned_username and not re.fullmatch(r"[A-Za-z0-9_]{5,32}", cleaned_username):
        return flash(
            _SYS_FLASH,
            "Bot username รูปแบบไม่ถูกต้อง — ต้องเป็นตัวอักษร A-Z, ตัวเลข, หรือ _ เท่านั้น "
            "ยาว 5-32 ตัวอักษร (ไม่ต้องมี @) ดูชื่อที่ถูกต้องได้จากโปรไฟล์บอทใน Telegram",
            "danger",
        )
    runtime_config.set_value(db, runtime_config.KEY_TELEGRAM_BOT_USERNAME, cleaned_username)
    db.commit()
    # Hot-apply: stop the old worker (if any) and start with the new token.
    effective = runtime_config.telegram_token(db)
    try:
        telegram_bot.stop()
        if effective:
            telegram_bot.start_in_background(effective)
            msg = "บันทึก + รีสตาร์ทบอทแล้ว"
        else:
            msg = "บันทึกแล้ว — token ว่าง บอทจึงหยุดทำงาน"
    except Exception as e:
        return flash(_SYS_FLASH, f"บันทึกแล้ว แต่รีสตาร์ทบอทไม่สำเร็จ: {e}", "warning")
    return flash(_SYS_FLASH, msg, "success")


@router.post("/system/telegram-stop")
def system_telegram_stop():
    telegram_bot.stop()
    return flash(_SYS_FLASH, "หยุดบอทแล้ว", "warning")


@router.post("/system/telegram-start")
def system_telegram_start(db: Session = Depends(get_db)):
    token = runtime_config.telegram_token(db)
    if not token:
        return flash(_SYS_FLASH,
                     "ยังไม่ได้ตั้ง Telegram token — กรอกในการ์ดด้านล่างก่อน",
                     "danger")
    try:
        telegram_bot.start_in_background(token)
        return flash(_SYS_FLASH, "เริ่มบอทแล้ว", "success")
    except Exception as e:
        return flash(_SYS_FLASH, f"เริ่มบอทไม่สำเร็จ: {e}", "danger")


@router.post("/system/save-smtp")
def system_save_smtp(
    db: Session = Depends(get_db),
    smtp_host: str = Form(""),
    smtp_port: str = Form("587"),
    smtp_user: str = Form(""),
    smtp_password: str = Form(""),
    smtp_from: str = Form(""),
    smtp_use_tls: str = Form(""),
    smtp_use_ssl: str = Form(""),
):
    cur = runtime_config.smtp_config(db)
    runtime_config.set_value(db, runtime_config.KEY_SMTP_HOST,
                             smtp_host.strip())
    runtime_config.set_value(db, runtime_config.KEY_SMTP_PORT,
                             smtp_port.strip() or "587")
    runtime_config.set_value(db, runtime_config.KEY_SMTP_USER,
                             smtp_user.strip())
    # password: empty submit keeps existing
    new_pw = _sensitive(smtp_password, bool(cur["password"]))
    if new_pw is not None:
        runtime_config.set_value(db, runtime_config.KEY_SMTP_PASSWORD, new_pw)
    runtime_config.set_value(db, runtime_config.KEY_SMTP_FROM,
                             smtp_from.strip())
    runtime_config.set_value(db, runtime_config.KEY_SMTP_USE_TLS,
                             "true" if smtp_use_tls else "false")
    runtime_config.set_value(db, runtime_config.KEY_SMTP_USE_SSL,
                             "true" if smtp_use_ssl else "false")
    db.commit()
    return flash(_SYS_FLASH, "บันทึกการตั้งค่า SMTP แล้ว", "success")


@router.post("/system/test-smtp")
def system_test_smtp(
    db: Session = Depends(get_db),
    to: str = Form(...),
):
    from ..email_sender import send_test_email
    to = to.strip()
    if "@" not in to:
        return flash(_SYS_FLASH, "รูปแบบอีเมลปลายทางไม่ถูกต้อง", "danger")
    ok, err = send_test_email(db, to)
    if ok:
        return flash(_SYS_FLASH, f"ส่งทดสอบไปที่ {to} เรียบร้อย", "success")
    return flash(_SYS_FLASH, f"ส่งไม่สำเร็จ: {err}", "danger")


@router.post("/system/save-general")
def system_save_general(
    db: Session = Depends(get_db),
    app_url: str = Form(""),
    app_name: str = Form(""),
    brand_font: str = Form(""),
    brand_effect: str = Form("none"),
    brand_color: str = Form(""),
    brand_color2: str = Form(""),
    use_custom_color: str = Form(""),
    brand_size: str = Form(""),
    brand_bold: str = Form(""),
    brand_underline: str = Form(""),
    brand_italic: str = Form(""),
):
    runtime_config.set_value(db, runtime_config.KEY_APP_URL, app_url.strip())
    runtime_config.set_value(db, runtime_config.KEY_APP_NAME, app_name.strip())
    runtime_config.set_value(db, runtime_config.KEY_BRAND_FONT, brand_font.strip())
    effect = brand_effect.strip()
    if effect not in runtime_config.BRAND_EFFECTS:
        effect = "none"
    runtime_config.set_value(db, runtime_config.KEY_BRAND_EFFECT, effect)
    # size stored as digits only ("" = per-context default); brand_bundle
    # clamps it to 8-96px, so an out-of-range value can't produce bad CSS.
    runtime_config.set_value(db, runtime_config.KEY_BRAND_SIZE,
                             "".join(c for c in brand_size if c.isdigit()))
    runtime_config.set_value(db, runtime_config.KEY_BRAND_BOLD,
                             "true" if brand_bold else "false")
    runtime_config.set_value(db, runtime_config.KEY_BRAND_UNDERLINE,
                             "true" if brand_underline else "false")
    runtime_config.set_value(db, runtime_config.KEY_BRAND_ITALIC,
                             "true" if brand_italic else "false")
    # The colour pickers always carry a value; only persist them when the
    # admin ticked "กำหนดสีเอง", otherwise store "" so the name keeps the
    # per-context theme colour (white in the sidebar, ink on the login card).
    if use_custom_color:
        runtime_config.set_value(db, runtime_config.KEY_BRAND_COLOR, brand_color.strip())
        runtime_config.set_value(db, runtime_config.KEY_BRAND_COLOR2, brand_color2.strip())
    else:
        runtime_config.set_value(db, runtime_config.KEY_BRAND_COLOR, "")
        runtime_config.set_value(db, runtime_config.KEY_BRAND_COLOR2, "")
    db.commit()
    return flash(_SYS_FLASH, "บันทึกการตั้งค่าทั่วไปแล้ว", "success")


_LOGO_MAX_BYTES = 500 * 1024  # 500KB -- a logo, not a hero image
_LOGO_ALLOWED_MIME = {"image/png", "image/jpeg", "image/svg+xml", "image/webp"}


def _bump_brand_version(db: Session, key: str) -> None:
    """Increment a branding asset's cache-buster so a just-changed logo/font
    shows at once despite the long browser cache on /branding/* (see
    KEY_BRAND_LOGO_VER / KEY_BRAND_FONT_VER). Caller commits."""
    cur = runtime_config.get_value(db, key, "0")
    nxt = (int(cur) + 1) if cur.isdigit() else 1
    runtime_config.set_value(db, key, str(nxt))


@router.post("/system/logo")
async def system_logo_upload(request: Request, db: Session = Depends(get_db)):
    """Upload the branding logo (shown on login, QR login, and above the app
    name in the sidebar). Stored as bytes in the singleton `branding` row --
    same DB-not-disk reasoning as User.signature."""
    require_supervisor(request, db)
    form = await request.form()
    upload = form.get("file")
    if not upload or not hasattr(upload, "file"):
        return flash(_SYS_FLASH, "ไม่ได้แนบไฟล์", "danger")
    content_type = (getattr(upload, "content_type", "") or "").lower()
    if content_type not in _LOGO_ALLOWED_MIME:
        return flash(_SYS_FLASH, "รองรับเฉพาะไฟล์ .png .jpg .svg หรือ .webp เท่านั้น", "danger")
    data = await upload.read()
    if len(data) > _LOGO_MAX_BYTES:
        return flash(_SYS_FLASH, "ไฟล์ใหญ่เกินไป (จำกัดไม่เกิน 500KB)", "danger")
    row = db.get(Branding, 1)
    if not row:
        row = Branding(id=1)
        db.add(row)
    row.logo = data
    row.logo_mime = content_type
    _bump_brand_version(db, runtime_config.KEY_BRAND_LOGO_VER)
    db.commit()
    return flash(_SYS_FLASH, "บันทึกโลโก้แล้ว", "success")


@router.post("/system/logo/delete")
def system_logo_delete(request: Request, db: Session = Depends(get_db)):
    require_supervisor(request, db)
    row = db.get(Branding, 1)
    if row:
        row.logo = None
        row.logo_mime = None
        _bump_brand_version(db, runtime_config.KEY_BRAND_LOGO_VER)
        db.commit()
    return flash(_SYS_FLASH, "ลบโลโก้แล้ว", "success")


@router.get("/branding/logo")
def branding_logo(db: Session = Depends(get_db)):
    """Public (see AuthGuardMiddleware.PUBLIC_PATHS) so the login/QR pages can
    show it before authentication. 404 when no logo is set -- the templates
    only emit the <img> when brand.has_logo, so this is just a safety net."""
    row = db.get(Branding, 1)
    if not row or not row.logo:
        return Response(status_code=404)
    # Cache aggressively: the <img> src carries a ?v= version that changes on
    # every upload/delete (see KEY_BRAND_LOGO_VER), so a stale cached logo can
    # never outlive a change. Without this the browser re-fetched on every
    # full-page navigation, making the logo visibly flicker/reload.
    return Response(
        content=row.logo,
        media_type=row.logo_mime or "image/png",
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


_FONT_MAX_BYTES = 2 * 1024 * 1024  # 2MB -- covers a TTF; woff2 is far smaller
_FONT_ALLOWED_MIME = {
    "font/woff2", "font/woff", "font/ttf", "font/otf",
    "application/font-sfnt", "application/x-font-ttf",
    "application/x-font-opentype", "application/octet-stream",
}
_FONT_ALLOWED_EXT = (".woff2", ".woff", ".ttf", ".otf")
# Some browsers send .ttf/.otf as application/octet-stream; fall back to the
# file extension in that case so a legit font isn't rejected on mime alone.
_FONT_EXT_MIME = {".woff2": "font/woff2", ".woff": "font/woff",
                  ".ttf": "font/ttf", ".otf": "font/otf"}


@router.post("/system/font")
async def system_font_upload(request: Request, db: Session = Depends(get_db)):
    """Upload a font used ONLY for the app name (served via @font-face as the
    'BrandCustomFont' family). Everything else on the page stays on the
    normal UI font. Stored as bytes in the singleton branding row."""
    require_supervisor(request, db)
    form = await request.form()
    upload = form.get("file")
    if not upload or not hasattr(upload, "file"):
        return flash(_SYS_FLASH, "ไม่ได้แนบไฟล์", "danger")
    fname = (getattr(upload, "filename", "") or "").lower()
    ext = next((e for e in _FONT_ALLOWED_EXT if fname.endswith(e)), None)
    content_type = (getattr(upload, "content_type", "") or "").lower()
    if not ext and content_type not in _FONT_ALLOWED_MIME:
        return flash(_SYS_FLASH, "รองรับเฉพาะไฟล์ฟอนต์ .woff2 .woff .ttf หรือ .otf", "danger")
    data = await upload.read()
    if len(data) > _FONT_MAX_BYTES:
        return flash(_SYS_FLASH, "ไฟล์ฟอนต์ใหญ่เกินไป (จำกัดไม่เกิน 2MB)", "danger")
    # Normalise the stored mime so @font-face gets a correct format() hint
    # even when the browser sent a generic octet-stream.
    mime = content_type if content_type in _FONT_ALLOWED_MIME and content_type != "application/octet-stream" else ""
    if not mime and ext:
        mime = _FONT_EXT_MIME[ext]
    row = db.get(Branding, 1)
    if not row:
        row = Branding(id=1)
        db.add(row)
    row.font_file = data
    row.font_mime = mime or "font/ttf"
    row.font_name = getattr(upload, "filename", "") or "custom-font"
    _bump_brand_version(db, runtime_config.KEY_BRAND_FONT_VER)
    db.commit()
    return flash(_SYS_FLASH, "อัปโหลดฟอนต์แล้ว — เลือก “ฟอนต์ที่อัปโหลด” ในช่องฟอนต์เพื่อใช้งาน", "success")


@router.post("/system/font/delete")
def system_font_delete(request: Request, db: Session = Depends(get_db)):
    require_supervisor(request, db)
    row = db.get(Branding, 1)
    if row:
        row.font_file = None
        row.font_mime = None
        row.font_name = None
        _bump_brand_version(db, runtime_config.KEY_BRAND_FONT_VER)
        db.commit()
    return flash(_SYS_FLASH, "ลบฟอนต์ที่อัปโหลดแล้ว", "success")


@router.get("/branding/font")
def branding_font(db: Session = Depends(get_db)):
    """Public so the login/QR pages can load the name's font before auth."""
    row = db.get(Branding, 1)
    if not row or not row.font_file:
        return Response(status_code=404)
    # Same reasoning as /branding/logo: cache hard, bust via the ?v= the
    # @font-face url carries. Without this the font re-downloaded on every
    # navigation and the app name visibly flickered (fallback font -> swap).
    return Response(
        content=row.font_file,
        media_type=row.font_mime or "font/ttf",
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


# --- เจ้าหน้าที่ดูแลระบบ (Users) — operates inside the Settings page tab ---
# The standalone /users page is gone; the table now lives inside /settings.
# Old /users URL just redirects to the Settings tab for backwards compat.
@router.get("/users")
def users_redirect():
    return RedirectResponse("/settings?tab=staff", status_code=303)


_USERS_FLASH_URL = "/settings?tab=staff"


def _other_active_admin_exists(db: Session, exclude_user_id: int) -> bool:
    """True if at least one OTHER active admin remains. Used to keep the last
    admin from being deleted / locked out / demoted into oblivion."""
    return (
        db.query(User)
        .filter(
            User.id != exclude_user_id,
            User.is_active.is_(True),
            User.role == UserRole.ADMIN,
        )
        .first()
        is not None
    )


@router.post("/users/new")
def users_new(
    request: Request,
    db: Session = Depends(get_db),
    username: str = Form(""),
    full_name: str = Form(""),
    password: str = Form(""),
    confirm_password: str = Form(""),
    force_change: str = Form(""),
    role: str = Form(UserRole.ADMIN),
    telegram_chat_id: str = Form(""),
    email: str = Form(""),
    employee_id: str = Form(""),
):
    values = dict(username=username, full_name=full_name, role=role,
                  telegram_chat_id=telegram_chat_id, email=email, employee_id=employee_id)
    u = username.strip()
    if not u or " " in u:
        return _settings_error(request, db, "staff", open_modal="newUserModal", values=values,
                               errors={"username": "ชื่อผู้ใช้ต้องไม่ว่างและไม่มีช่องว่าง"})
    err = validate_password_strength(password, u)
    if err:
        return _settings_error(request, db, "staff", open_modal="newUserModal", values=values,
                               errors={"password": err})
    if password != confirm_password:
        return _settings_error(request, db, "staff", open_modal="newUserModal", values=values,
                               errors={"confirm_password": "รหัสผ่านทั้งสองช่องไม่ตรงกัน"})
    if db.query(User).filter(User.username == u).first():
        return _settings_error(request, db, "staff", open_modal="newUserModal", values=values,
                               errors={"username": f"มีผู้ใช้ '{u}' อยู่แล้ว"})
    if role not in UserRole.SELECTABLE:
        role = UserRole.ADMIN
    # Staff is a restricted, ticket-only login (see _grant_staff_session())
    # -- it must always be tied to a real employee identity, or the account
    # can never do anything useful once it logs in.
    linked_employee_id = None
    if role == UserRole.STAFF:
        linked_employee_id = int(employee_id) if employee_id.strip().isdigit() else None
        if not linked_employee_id or not db.get(Employee, linked_employee_id):
            return _settings_error(request, db, "staff", open_modal="newUserModal", values=values,
                                   errors={"employee_id": "กรุณาเลือกพนักงานที่ผูกกับบัญชีนี้"})
    tg = telegram_chat_id.strip() or None
    if tg and db.query(User).filter(User.telegram_chat_id == tg).first():
        return _settings_error(request, db, "staff", open_modal="newUserModal", values=values,
                               errors={"telegram_chat_id": "Telegram ID นี้มีผู้ใช้งานแล้ว"})
    em = email.strip()
    if em and "@" not in em:
        return _settings_error(request, db, "staff", open_modal="newUserModal", values=values,
                               errors={"email": "รูปแบบอีเมลไม่ถูกต้อง"})
    # A Staff session never reaches /change-password (it's not in
    # AuthGuardMiddleware's employee_session allow-list) -- forcing this
    # on would strand the account on next login, so it's never honored for
    # this role regardless of the checkbox.
    force_change_requested = force_change == "1" and role != UserRole.STAFF
    db.add(User(
        username=u,
        password_hash=hash_password(password),
        full_name=full_name.strip() or None,
        role=role,
        employee_id=linked_employee_id,
        telegram_chat_id=tg,
        email=em or None,
        is_active=True,
        is_locked=False,
        is_available=True,
        must_change_password=force_change_requested,
    ))
    db.commit()
    msg = f"เพิ่ม '{u}' แล้ว"
    if force_change_requested:
        msg += " (จะถูกบังคับเปลี่ยนรหัสผ่านครั้งแรก)"
    return flash(_USERS_FLASH_URL, msg)


@router.post("/users/{user_id}/reset-password")
def users_reset_password(
    user_id: int,
    request: Request,
    db: Session = Depends(get_db),
    new_password: str = Form(""),
):
    user = db.get(User, user_id)
    if not user:
        return flash(_USERS_FLASH_URL, "ไม่พบผู้ใช้", "danger", open_modal=f"editModal-{user_id}")
    err = validate_password_strength(new_password, user.username)
    if err:
        return _settings_error(request, db, "staff", open_modal=f"editModal-{user_id}",
                               errors={"new_password": err})
    user.password_hash = hash_password(new_password)
    user.must_change_password = True
    user.is_locked = False
    user.locked_until = None
    user.failed_attempts = 0
    db.commit()
    return flash(_USERS_FLASH_URL,
                 f"รีเซ็ตรหัสผ่านของ '{user.username}' แล้ว — บังคับเปลี่ยนตอน login ครั้งต่อไป",
                 open_modal=f"editModal-{user_id}")


@router.post("/users/{user_id}/unlock")
def users_unlock(user_id: int, db: Session = Depends(get_db)):
    user = db.get(User, user_id)
    if user:
        user.is_locked = False
        user.locked_until = None    # also clear the time-based lockout
        user.failed_attempts = 0
        db.commit()
    return flash(_USERS_FLASH_URL, "ปลดล็อกบัญชีแล้ว", open_modal=f"editModal-{user_id}")


@router.post("/users/{user_id}/disable-totp")
def users_disable_totp(user_id: int, db: Session = Depends(get_db)):
    """Admin override: turn off TOTP for a user who lost their phone.
    The user will be able to log in with password alone until they
    re-enable TOTP themselves from /totp-setup."""
    user = db.get(User, user_id)
    if user:
        user.totp_enabled = False
        user.totp_secret = None
        db.commit()
    return flash(_USERS_FLASH_URL, "ปิด 2FA ของบัญชีนี้แล้ว", "warning", open_modal=f"editModal-{user_id}")


@router.post("/users/{user_id}/toggle-active")
def users_toggle_active(user_id: int, request: Request, db: Session = Depends(get_db)):
    user = db.get(User, user_id)
    if not user:
        return flash(_USERS_FLASH_URL, "ไม่พบผู้ใช้", "danger")
    if user.id == request.session.get("user_id"):
        return flash(_USERS_FLASH_URL, "ปิดบัญชีของตัวเองไม่ได้", "danger")
    if user.is_active and not _other_active_admin_exists(db, user.id):
        return flash(_USERS_FLASH_URL, "ปิดบัญชีไม่ได้ — นี่คือแอดมินคนสุดท้าย", "danger")
    user.is_active = not user.is_active
    db.commit()
    return flash(_USERS_FLASH_URL, "อัปเดตสถานะแล้ว")


@router.post("/users/{user_id}/toggle-available")
def users_toggle_available(user_id: int, db: Session = Depends(get_db)):
    user = db.get(User, user_id)
    if user:
        user.is_available = not user.is_available
        db.commit()
    return flash(_USERS_FLASH_URL, "อัปเดตสถานะ Auto Queue เรียบร้อยแล้ว", open_modal=f"editModal-{user_id}")


@router.post("/users/{user_id}/toggle-notify-telegram")
def users_toggle_notify_telegram(user_id: int, db: Session = Depends(get_db)):
    user = db.get(User, user_id)
    if user:
        user.notify_telegram = not user.notify_telegram
        db.commit()
    return flash(_USERS_FLASH_URL, "อัปเดตการรับแจ้งเตือน Telegram แล้ว", open_modal=f"editModal-{user_id}")


@router.post("/users/{user_id}/toggle-notify-email")
def users_toggle_notify_email(user_id: int, db: Session = Depends(get_db)):
    user = db.get(User, user_id)
    if user:
        # No address = nowhere to send; refuse to turn the opt-in on.
        if not user.email:
            return flash(_USERS_FLASH_URL,
                         "กรอกอีเมลของบัญชีนี้ก่อน จึงจะเปิดรับแจ้งเตือนทางอีเมลได้", "danger",
                         open_modal=f"editModal-{user_id}")
        user.notify_email = not user.notify_email
        db.commit()
    return flash(_USERS_FLASH_URL, "อัปเดตการรับแจ้งเตือนทางอีเมลแล้ว", open_modal=f"editModal-{user_id}")


@router.post("/users/{user_id}/toggle-transfer-tickets")
def users_toggle_transfer_tickets(user_id: int, db: Session = Depends(get_db)):
    """Broadens the "มอบหมาย" (transfer to someone else) card, normally
    หัวหน้า-only, to this specific admin -- see CLAUDE.md "Ticket transfer +
    timeline-visibility permissions". Lives in its own staff-table column,
    not the per-user edit modal (see "Staff table columns"), so no
    open_modal on the flash."""
    user = db.get(User, user_id)
    if user:
        user.can_transfer_tickets = not user.can_transfer_tickets
        db.commit()
    return flash(_USERS_FLASH_URL, "อัปเดตสิทธิ์การมอบหมายงานแล้ว")


@router.post("/users/{user_id}/toggle-view-timeline")
def users_toggle_view_timeline(user_id: int, db: Session = Depends(get_db)):
    """Gates the ticket detail page's "ประวัติ" history card for this
    specific admin -- see CLAUDE.md "Ticket transfer + timeline-visibility
    permissions". Own staff-table column, same reasoning as above."""
    user = db.get(User, user_id)
    if user:
        user.can_view_timeline = not user.can_view_timeline
        db.commit()
    return flash(_USERS_FLASH_URL, "อัปเดตสิทธิ์การดูประวัติงานแล้ว")


@router.post("/users/{user_id}/basic")
def users_set_basic(user_id: int, request: Request, db: Session = Depends(get_db),
                    full_name: str = Form(""), role: str = Form(...),
                    email: str = Form(""), employee_id: str = Form("")):
    """ชื่อจริง + ตำแหน่ง + อีเมล for one account, saved together from the
    'ข้อมูลพื้นฐาน' card in the edit-user modal."""
    user = db.get(User, user_id)
    if not user:
        return flash(_USERS_FLASH_URL, "ไม่พบผู้ใช้", "danger", open_modal=f"editModal-{user_id}")
    if role not in UserRole.SELECTABLE:
        return flash(_USERS_FLASH_URL, "ตำแหน่งไม่ถูกต้อง", "danger", open_modal=f"editModal-{user_id}")
    # A lone account in the whole system must stay Manager -- otherwise a
    # solo Admin could lock themselves out of every supervisor-only action
    # (manual assign, verifier signature, full reset, data purge) with no
    # one else around to grant it back. The role <select> is disabled
    # client-side for this case too; this is the real boundary.
    if db.query(func.count(User.id)).scalar() == 1:
        role = UserRole.SUPERVISOR
    # demoting yourself away from admin while you're the last admin
    elif (user.id == request.session.get("user_id") and user.role == UserRole.ADMIN
            and role != UserRole.ADMIN and not _other_active_admin_exists(db, user.id)):
        return flash(_USERS_FLASH_URL, "เปลี่ยนตำแหน่งไม่ได้ — นี่คือแอดมินคนสุดท้าย", "danger",
                     open_modal=f"editModal-{user_id}")
    # Staff is a restricted, ticket-only login (see _grant_staff_session())
    # -- it must always be tied to a real employee identity.
    if role == UserRole.STAFF:
        linked_employee_id = int(employee_id) if employee_id.strip().isdigit() else None
        if not linked_employee_id or not db.get(Employee, linked_employee_id):
            return flash(_USERS_FLASH_URL, "กรุณาเลือกพนักงานที่ผูกกับบัญชีนี้", "danger",
                         open_modal=f"editModal-{user_id}")
        user.employee_id = linked_employee_id
    em = email.strip()
    if em and "@" not in em:
        return _settings_error(request, db, "staff", open_modal=f"editModal-{user_id}",
                               values={"email": email},
                               errors={"email": "รูปแบบอีเมลไม่ถูกต้อง"})
    user.full_name = full_name.strip() or None
    user.role = role
    user.email = em or None
    # Email is the delivery address for the notify_email opt-in; clearing it
    # turns the opt-in off so we never keep notify_email=True with no target.
    if not user.email:
        user.notify_email = False
    db.commit()
    return flash(_USERS_FLASH_URL, "บันทึกข้อมูลพื้นฐานแล้ว", open_modal=f"editModal-{user_id}")


@router.post("/users/{user_id}/telegram")
def users_set_telegram(user_id: int, request: Request, db: Session = Depends(get_db),
                       telegram_chat_id: str = Form("")):
    user = db.get(User, user_id)
    if not user:
        return flash(_USERS_FLASH_URL, "ไม่พบผู้ใช้", "danger", open_modal=f"editModal-{user_id}")
    tg = telegram_chat_id.strip() or None
    if tg:
        clash = db.query(User).filter(User.telegram_chat_id == tg, User.id != user.id).first()
        if clash:
            return _settings_error(request, db, "staff", open_modal=f"editModal-{user_id}",
                                   values={"telegram_chat_id": telegram_chat_id},
                                   errors={"telegram_chat_id": "Telegram ID นี้มีผู้ใช้งานแล้ว"})
    user.telegram_chat_id = tg
    db.commit()
    return flash(_USERS_FLASH_URL, "บันทึก Telegram ID แล้ว", open_modal=f"editModal-{user_id}")


_SIGNATURE_MAX_BYTES = 300 * 1024  # 300KB -- a signature crop, not a photo
_SIGNATURE_ALLOWED_MIME = {"image/png", "image/jpeg"}


@router.post("/users/{user_id}/signature")
async def users_set_signature(user_id: int, request: Request, db: Session = Depends(get_db)):
    """Uploaded once per staff account, shown on the F-IT-01 print instead
    of a blank signature line -- see 'ผู้ซ่อม'/'ผู้ตรวจสอบ' in ticket_print.html.
    Stored as raw bytes in the DB (not on disk): the app container has no
    persistent volume for arbitrary uploads, and this way it's automatically
    covered by the existing mysqldump backup."""
    user = db.get(User, user_id)
    if not user:
        return flash(_USERS_FLASH_URL, "ไม่พบผู้ใช้", "danger", open_modal=f"editModal-{user_id}")
    form = await request.form()
    upload = form.get("file")
    if not upload or not hasattr(upload, "file"):
        return flash(_USERS_FLASH_URL, "ไม่ได้แนบไฟล์", "danger", open_modal=f"editModal-{user_id}")
    content_type = getattr(upload, "content_type", "") or ""
    if content_type not in _SIGNATURE_ALLOWED_MIME:
        return flash(_USERS_FLASH_URL, "รองรับเฉพาะไฟล์ .png หรือ .jpg เท่านั้น", "danger",
                     open_modal=f"editModal-{user_id}")
    data = await upload.read()
    if len(data) > _SIGNATURE_MAX_BYTES:
        return flash(_USERS_FLASH_URL, "ไฟล์ใหญ่เกินไป (จำกัดไม่เกิน 300KB)", "danger",
                     open_modal=f"editModal-{user_id}")
    user.signature = data
    user.signature_mime = content_type
    db.commit()
    return flash(_USERS_FLASH_URL, f"บันทึกลายเซ็นของ '{user.username}' แล้ว", open_modal=f"editModal-{user_id}")


@router.post("/users/{user_id}/signature/delete")
def users_delete_signature(user_id: int, db: Session = Depends(get_db)):
    user = db.get(User, user_id)
    if user:
        user.signature = None
        user.signature_mime = None
        # Deleting the active verifier's own signature must clear the
        # setting too -- otherwise the toggle would show ON and disabled
        # at once (a contradictory state) until someone else is picked.
        if runtime_config.verifier_signature_user_id(db) == user_id:
            runtime_config.set_value(db, runtime_config.KEY_VERIFIER_SIGNATURE_USER_ID, "")
        db.commit()
    return flash(_USERS_FLASH_URL, "ลบลายเซ็นแล้ว", open_modal=f"editModal-{user_id}")


@router.get("/users/{user_id}/signature-image")
def users_signature_image(user_id: int, db: Session = Depends(get_db)):
    user = db.get(User, user_id)
    if not user or not user.signature:
        return Response(status_code=404)
    return Response(content=user.signature, media_type=user.signature_mime or "image/png")


@router.post("/settings/verifier-signature")
def settings_verifier_signature(request: Request, db: Session = Depends(get_db),
                                user_id: str = Form("")):
    """Fallback-only default for which supervisor's signature prints as
    'ผู้ตรวจสอบ' (see runtime_config.KEY_VERIFIER_SIGNATURE_USER_ID) --
    since 2026-09-10 most tickets are covered instead by
    Ticket.verified_by_user_id (whoever actually resolved the ticket, see
    _resolve_ticket_verifier()); this only matters for a ticket that
    predates that column or whose resolving account was deleted."""
    require_supervisor(request, db)
    uid = user_id.strip()
    if uid:
        target = db.get(User, int(uid))
        if not target or target.role != UserRole.SUPERVISOR:
            return flash(_USERS_FLASH_URL, "เลือกได้เฉพาะผู้ใช้ที่เป็นหัวหน้า", "danger")
        if not target.signature:
            return flash(_USERS_FLASH_URL, "ผู้ใช้นี้ยังไม่ได้อัปโหลดลายเซ็น", "danger")
    runtime_config.set_value(db, runtime_config.KEY_VERIFIER_SIGNATURE_USER_ID, uid)
    db.commit()
    return flash(_USERS_FLASH_URL, "บันทึกลายเซ็นผู้ตรวจสอบแล้ว")


@router.post("/users/{user_id}/delete")
def users_delete(user_id: int, request: Request, db: Session = Depends(get_db)):
    user = db.get(User, user_id)
    if not user:
        return flash(_USERS_FLASH_URL, "ไม่พบผู้ใช้", "danger")
    if user.id == request.session.get("user_id"):
        return flash(_USERS_FLASH_URL, "ลบบัญชีของตัวเองไม่ได้", "danger")
    if user.role == UserRole.ADMIN and not _other_active_admin_exists(db, user.id):
        return flash(_USERS_FLASH_URL, "ลบไม่ได้ — นี่คือแอดมินคนสุดท้าย", "danger")
    # Soft delete: keep history if they own tickets.
    if user.tickets:
        user.is_active = False
        msg = f"ปิดบัญชี '{user.username}' (มีประวัติใบงาน — ไม่ลบจริง)"
    else:
        db.delete(user)
        msg = f"ลบ '{user.username}' แล้ว"
    db.commit()
    return flash(_USERS_FLASH_URL, msg)


# --- chart data helpers (used by the Dashboard) ----------------------------
def _trend_daily(db, days: int) -> dict:
    """Per-day buckets for tickets created vs resolved over the last N days."""
    today = date.today()
    start = today - timedelta(days=days - 1)
    labels = [(start + timedelta(days=i)).isoformat() for i in range(days)]
    created = OrderedDict((l, 0) for l in labels)
    resolved = OrderedDict((l, 0) for l in labels)
    start_dt = datetime(start.year, start.month, start.day)
    for (dt,) in db.query(Ticket.created_at).filter(
        Ticket.created_at.isnot(None), Ticket.created_at >= start_dt
    ).all():
        k = dt.date().isoformat()
        if k in created:
            created[k] += 1
    for (dt,) in db.query(Ticket.resolved_at).filter(
        Ticket.resolved_at.isnot(None), Ticket.resolved_at >= start_dt
    ).all():
        k = dt.date().isoformat()
        if k in resolved:
            resolved[k] += 1
    return {"labels": labels,
            "created": list(created.values()),
            "resolved": list(resolved.values())}


def _trend_monthly(db, months: int) -> dict:
    """Per-month buckets (YYYY-MM) for the last N months."""
    today = date.today()
    y, m = today.year, today.month
    labels = []
    for _ in range(months):
        labels.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m <= 0:
            m += 12
            y -= 1
    labels.reverse()
    created = OrderedDict((l, 0) for l in labels)
    resolved = OrderedDict((l, 0) for l in labels)
    sy, sm = labels[0].split("-")
    start_dt = datetime(int(sy), int(sm), 1)
    for (dt,) in db.query(Ticket.created_at).filter(
        Ticket.created_at.isnot(None), Ticket.created_at >= start_dt
    ).all():
        k = f"{dt.year:04d}-{dt.month:02d}"
        if k in created:
            created[k] += 1
    for (dt,) in db.query(Ticket.resolved_at).filter(
        Ticket.resolved_at.isnot(None), Ticket.resolved_at >= start_dt
    ).all():
        k = f"{dt.year:04d}-{dt.month:02d}"
        if k in resolved:
            resolved[k] += 1
    return {"labels": labels,
            "created": list(created.values()),
            "resolved": list(resolved.values())}


# --- ผลการดำเนินการ (TicketResultOption) helpers ---------------------------
# These replace the old hardcoded `Ticket.result != TicketResult.DUPLICATE`
# checks scattered across the dashboard/reports/AI-indexing code. Each
# returns an EXCLUDED-values set (NOT a set of values to include) so a
# `Ticket.result` value that predates this table entirely (old "resolved"/
# "breakdown" rows, or any future data oddity) still counts/requires by
# default -- exactly matching the pre-2026-09-01 behavior where only an
# exact "duplicate" match was ever excluded, nothing else.
def _mttr_excluded_result_values(db: Session) -> set[str]:
    return {o.value for o in db.query(TicketResultOption)
            .filter(TicketResultOption.count_in_mttr.is_(False)).all()}


def _root_cause_excluded_result_values(db: Session) -> set[str]:
    return {o.value for o in db.query(TicketResultOption)
            .filter(TicketResultOption.requires_root_cause.is_(False)).all()}


def _ticket_result_labels(db: Session) -> dict[str, str]:
    """Display label for every `Ticket.result` value this app has ever
    written -- legacy pre-table values (TicketResult.LEGACY_LABELS) merged
    with every live TicketResultOption row (built-in or custom), the
    latter winning on overlap."""
    options = db.query(TicketResultOption).all()
    return {**TicketResult.LEGACY_LABELS, **{o.value: o.name for o in options}}


# --- home / dashboard ------------------------------------------------------
@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request, db: Session = Depends(get_db)):
    today = date.today()
    today_start = datetime(today.year, today.month, today.day)
    week_start = today_start - timedelta(days=today.weekday())
    stale_cutoff = datetime.utcnow() - timedelta(days=60)
    av_warn_cutoff = today + timedelta(days=30)
    month_start = datetime(today.year, today.month, 1)

    # --- Ticket stats ---
    rows = db.query(Ticket.status, func.count(Ticket.id)).group_by(Ticket.status).all()
    by_status = {s: 0 for s in TicketStatus.ALL}
    by_status.update({s: n for s, n in rows})
    open_count = sum(by_status[s] for s in TicketStatus.OPEN_STATES)

    urgent_count = db.query(func.count(Ticket.id)).filter(
        Ticket.priority == Priority.HIGH,
        Ticket.status.in_(TicketStatus.OPEN_STATES),
    ).scalar() or 0

    overdue_count = db.query(func.count(Ticket.id)).filter(
        Ticket.due_date.isnot(None),
        Ticket.due_date < today,
        Ticket.status.in_(TicketStatus.OPEN_STATES),
    ).scalar() or 0

    resolved_today = db.query(func.count(Ticket.id)).filter(
        Ticket.resolved_at.isnot(None),
        Ticket.resolved_at >= today_start,
    ).scalar() or 0

    resolved_this_week = db.query(func.count(Ticket.id)).filter(
        Ticket.resolved_at.isnot(None),
        Ticket.resolved_at >= week_start,
    ).scalar() or 0

    # --- Asset alerts ---
    av_warn_count = db.query(func.count(Asset.id)).filter(
        Asset.antivirus_expiry.isnot(None),
        Asset.antivirus_expiry <= av_warn_cutoff,
        Asset.antivirus_expiry >= today,
    ).scalar() or 0

    av_expired_count = db.query(func.count(Asset.id)).filter(
        Asset.antivirus_expiry.isnot(None),
        Asset.antivirus_expiry < today,
    ).scalar() or 0

    warranty_warn_count = db.query(func.count(Asset.id)).filter(
        Asset.warranty_expiry.isnot(None),
        Asset.warranty_expiry <= av_warn_cutoff,
        Asset.warranty_expiry >= today,
    ).scalar() or 0

    stale_sync_count = db.query(func.count(Asset.id)).filter(
        Asset.last_sync.isnot(None),
        Asset.last_sync < stale_cutoff,
    ).scalar() or 0

    # --- Workload per admin (open tickets only) ---
    workload = (
        db.query(User, func.count(Ticket.id))
        .outerjoin(
            Ticket,
            (Ticket.assigned_user_id == User.id)
            & (Ticket.status.in_(TicketStatus.OPEN_STATES)),
        )
        .filter(
            User.is_active.is_(True),
            User.role.in_(UserRole.ALL),
        )
        .group_by(User.id)
        .order_by(User.username)
        .all()
    )
    workload_max = max((n for _, n in workload), default=0) or 1

    recent_tickets = (
        db.query(Ticket).order_by(Ticket.created_at.desc()).limit(8).all()
    )
    recent_events = (
        db.query(TicketEvent).order_by(TicketEvent.created_at.desc()).limit(8).all()
    )
    total_assets = db.query(Asset).count()

    # --- Consumables stock ---
    total_consumable_types = db.query(func.count(Consumable.id)).scalar() or 0
    low_stock_items = (
        db.query(Consumable)
        .filter(Consumable.stock_qty <= Consumable.low_stock_threshold)
        .order_by(Consumable.stock_qty)
        .limit(8)
        .all()
    )
    low_stock_count = db.query(func.count(Consumable.id)).filter(
        Consumable.stock_qty <= Consumable.low_stock_threshold,
    ).scalar() or 0
    # "ใช้มากสุด" tab in the same card, right next to "ใกล้หมด" -- a
    # distinct, complementary question (what's actually being consumed
    # this month, not what's running low) merged into one widget rather
    # than a separate carousel chart, per the user's explicit request.
    consumable_usage_items = [
        {"id": cid, "name": name, "unit": unit, "qty": int(qty)}
        for cid, name, unit, qty in
        db.query(Consumable.id, Consumable.name, Consumable.unit, func.sum(ConsumableIssue.qty))
          .join(ConsumableIssue, ConsumableIssue.consumable_id == Consumable.id)
          .filter(ConsumableIssue.issued_at >= month_start)
          .group_by(Consumable.id, Consumable.name, Consumable.unit)
          .order_by(func.sum(ConsumableIssue.qty).desc())
          .limit(10).all()
    ]

    # --- Expiring-asset lists for the warranty / Antivirus slide ---
    # The user renews antivirus per-department, so they want a sortable list
    # of "what's about to die" with employee + department visible, not a
    # bucketed chart. Limit to 12 nearest per side; expired-first via asc().
    cutoff = today + timedelta(days=30)
    warranty_expiring = (
        db.query(Asset)
        .filter(Asset.warranty_expiry.isnot(None),
                Asset.warranty_expiry <= cutoff)
        .order_by(Asset.warranty_expiry.asc())
        .limit(12).all()
    )
    antivirus_expiring = (
        db.query(Asset)
        .filter(Asset.antivirus_expiry.isnot(None),
                Asset.antivirus_expiry <= cutoff)
        .order_by(Asset.antivirus_expiry.asc())
        .limit(12).all()
    )

    # Backwards-compat helper map used by some KPI templates.
    pending = {s: by_status.get(s, 0) for s in TicketStatus.OPEN_STATES}
    by_status_with_aliases = dict(by_status)

    # --- Onboarding checklist (first-run guidance) ---
    # Auto-detects each item from DB state. The banner renders only when
    # the admin hasn't dismissed it AND at least one item is incomplete.
    # Dismissal is system-wide (Setting key), so once any admin says "I'm
    # done with setup", subsequent admins don't see it either.
    onboarding = None
    dismissed = assignment.get_setting(db, "onboarding_dismissed") == "1"
    if not dismissed:
        smtp_cfg = runtime_config.smtp_config(db)
        current_user = db.get(User, request.session.get("user_id"))
        tasks = [
            {
                "title": "ตั้งรหัสผ่านของแอดมิน",
                "hint": "เปลี่ยนรหัสผ่านตั้งต้น (admin/admin) เป็นรหัสที่ใช้จริง",
                "href": "/change-password",
                "done": bool(current_user and not current_user.must_change_password),
            },
            {
                "title": "เปิด 2FA บนบัญชีของคุณ",
                "hint": "เพิ่มความปลอดภัยด้วยรหัส 6 หลักจาก Google Authenticator",
                "href": "/totp-setup",
                "done": bool(current_user and current_user.totp_enabled),
            },
            {
                "title": "ตั้งค่า Telegram bot",
                "hint": "ให้พนักงานแจ้งซ่อมผ่านบอท + รับแจ้งเตือนสถานะ",
                "href": "/settings?tab=system",
                "done": bool(runtime_config.telegram_token(db)),
            },
            {
                "title": "ตั้งค่า SMTP (ส่งอีเมล)",
                "hint": 'ใช้ในฟังก์ชัน "ลืมรหัสผ่าน" และแจ้งเตือนทาง email',
                "href": "/settings?tab=system",
                "done": bool(smtp_cfg["host"]),
            },
            {
                "title": "เพิ่มพนักงานคนแรก",
                "hint": "พนักงานคือผู้ใช้อุปกรณ์ + ผู้แจ้งซ่อมผ่านบอท",
                "href": "/employees",
                "done": db.query(Employee).count() > 0,
            },
            {
                "title": "เพิ่มหัวข้อแจ้งซ่อม",
                "hint": "บอทใช้หัวข้อเหล่านี้เป็นเมนูตอนพนักงานพิมพ์ /new",
                "href": "/settings?tab=topics",
                "done": db.query(TicketTopic).filter(TicketTopic.is_active.is_(True)).count() > 0,
            },
        ]
        n_done = sum(1 for t in tasks if t["done"])
        # Hide the banner automatically once everything is checked off,
        # even if the admin never explicitly dismissed it.
        if n_done < len(tasks):
            onboarding = {
                "tasks": tasks,    # NOT "items" — that shadows dict.items() in Jinja
                "done": n_done,
                "total": len(tasks),
                "pct": int(round(n_done / len(tasks) * 100)),
            }

    # --- IATF metrics (current month) ---
    mttr_excluded = _mttr_excluded_result_values(db)
    root_cause_excluded = _root_cause_excluded_result_values(db)
    done_this_month = db.query(Ticket).filter(
        Ticket.created_at >= month_start,
        Ticket.status == TicketStatus.DONE,
    ).all()
    repaired_this_month = [t for t in done_this_month
                           if t.resolved_at and t.created_at
                           and t.result not in mttr_excluded]
    mttr_this_month = None
    if repaired_this_month:
        total_mins = sum(
            (t.resolved_at - t.created_at).total_seconds() / 60
            for t in repaired_this_month
        )
        mttr_this_month = round(total_mins / len(repaired_this_month))
    downtime_this_month = sum(
        t.downtime_minutes for t in done_this_month if t.downtime_minutes
    )
    missing_root_cause = db.query(func.count(Ticket.id)).filter(
        Ticket.created_at >= month_start,
        Ticket.status == TicketStatus.DONE,
        Ticket.root_cause.is_(None),
        Ticket.result.notin_(root_cause_excluded),
    ).scalar() or 0

    # --- Drill-down breakdowns (2026-09-07) --------------------------------
    # Clicking a bar in "อุปกรณ์ตามประเภท" / "ใบแจ้งซ่อมตามสาขา" opens a modal
    # showing that same slice split by department -- built here, alongside
    # the two summary aggregations below, keyed by the exact same display
    # name each summary chart already uses ("Unknown" / "ไม่ระบุสาขา" etc.),
    # so the drill-down can never disagree with what was actually clicked.
    # Department comes from Asset.employee.department for assets (Asset has
    # no department column of its own) and from Ticket.department (snapshotted
    # at ticket-creation time) for tickets -- no new query shape invented,
    # just a second GROUP BY key alongside the existing ones.
    def _dept_breakdown(counts: dict) -> dict:
        return {
            key: [
                {"name": name, "value": n}
                for name, n in sorted(dept_counts.items(), key=lambda kv: -kv[1])
            ]
            for key, dept_counts in counts.items()
        }

    asset_type_by_dept: dict = {}
    for t, dept in (
        db.query(Asset.asset_type, Employee.department)
          .outerjoin(Employee, Asset.employee_id == Employee.id)
          .all()
    ):
        bucket = asset_type_by_dept.setdefault(t or "Unknown", {})
        dept_name = dept or "ไม่มีผู้ใช้งาน"
        bucket[dept_name] = bucket.get(dept_name, 0) + 1

    branch_by_dept: dict = {}
    for b, dept in (
        db.query(Ticket.branch, Ticket.department)
          .filter(Ticket.created_at >= month_start)
          .all()
    ):
        bucket = branch_by_dept.setdefault(b or "ไม่ระบุสาขา", {})
        dept_name = dept or "ไม่ระบุแผนก"
        bucket[dept_name] = bucket.get(dept_name, 0) + 1

    # --- Claim-delay KPI (2026-09-17) --------------------------------------
    # A deliberately separate, internal-only ops metric from the IATF
    # downtime/MTTR numbers above -- see CLAUDE.md "Claim-time KPI" for the
    # full reasoning. `downtime_minutes` already always reflects the real,
    # un-gameable elapsed time from creation to actual close (a slow claim
    # still shows up there in full), but it says nothing about *who* is
    # slow to claim in the first place -- this does, using the pre-existing
    # `Ticket.assigned_at` timestamp (already stamped on every claim/assign/
    # reassign path in assignment.py, just never surfaced anywhere before).
    # Scoped to this month, same as the branch chart right below, and only
    # over tickets that have actually been claimed (assigned_at is set) --
    # an unclaimed ticket has no claim time yet, not a zero one.
    claim_minutes_by_staff: dict[int, list[float]] = {}
    for uid, created, assigned in (
        db.query(Ticket.assigned_user_id, Ticket.created_at, Ticket.assigned_at)
          .filter(Ticket.created_at >= month_start, Ticket.assigned_at.isnot(None))
          .all()
    ):
        if uid and created and assigned:
            claim_minutes_by_staff.setdefault(uid, []).append(
                (assigned - created).total_seconds() / 60
            )
    claim_time_by_staff = []
    if claim_minutes_by_staff:
        staff_rows = (
            db.query(User.id, User.full_name, User.username)
              .filter(User.id.in_(claim_minutes_by_staff.keys())).all()
        )
        staff_names = {uid: (full_name or username) for uid, full_name, username in staff_rows}
        claim_time_by_staff = sorted(
            (
                {
                    "name": staff_names.get(uid, f"#{uid}"),
                    # Hours, not minutes -- a claim delay worth flagging is
                    # usually measured in hours (or days), and whole-hour
                    # values read far more naturally on a bar chart's axis.
                    "value": round(sum(mins) / len(mins) / 60, 1),
                }
                for uid, mins in claim_minutes_by_staff.items()
            ),
            key=lambda d: -d["value"],
        )

    chart_data = {
        "trend": {
            "30d": _trend_daily(db, 30),
            "90d": _trend_daily(db, 90),
            "12m": _trend_monthly(db, 12),
        },
        "pending": pending,
        "asset_status": [
            {"name": s or "Unknown", "value": int(n)}
            for s, n in db.query(Asset.status, func.count(Asset.id))
                         .group_by(Asset.status).all()
        ],
        "asset_type": [
            {"name": t or "Unknown", "value": int(n)}
            for t, n in db.query(Asset.asset_type, func.count(Asset.id))
                         .group_by(Asset.asset_type).all()
        ],
        "asset_type_by_dept": _dept_breakdown(asset_type_by_dept),
        # Moved here from the /reports/tickets page (2026-09-03, at the
        # user's request) — a live snapshot instead of a period-filtered
        # table, scoped to *this month's* ticket volume (a hotspot view,
        # matching the IATF metrics' month_start scoping just above). A
        # matching "by priority" chart was built the same way but then
        # dropped entirely -- the user pointed out its most important
        # slice (ด่วน / high-priority open count) just duplicated the
        # urgent_count badge already shown above the fold, so a whole
        # donut chart for it wasn't worth the space. Don't re-add it
        # without addressing that overlap.
        "by_branch": [
            {"name": b or "ไม่ระบุสาขา", "value": int(n)}
            for b, n in db.query(Ticket.branch, func.count(Ticket.id))
                          .filter(Ticket.created_at >= month_start)
                          .group_by(Ticket.branch)
                          .order_by(func.count(Ticket.id).desc()).all()
        ],
        "branch_by_dept": _dept_breakdown(branch_by_dept),
        "claim_time_by_staff": claim_time_by_staff,
    }

    return templates.TemplateResponse(
        "dashboard.html",
        ctx(
            request,
            db,
            by_status=by_status,
            open_count=open_count,
            urgent_count=urgent_count,
            overdue_count=overdue_count,
            resolved_today=resolved_today,
            resolved_this_week=resolved_this_week,
            av_warn_count=av_warn_count,
            av_expired_count=av_expired_count,
            warranty_warn_count=warranty_warn_count,
            stale_sync_count=stale_sync_count,
            workload=workload,
            workload_max=workload_max,
            recent_tickets=recent_tickets,
            recent_events=recent_events,
            total_assets=total_assets,
            total_consumable_types=total_consumable_types,
            low_stock_items=low_stock_items,
            consumable_usage_items=consumable_usage_items,
            low_stock_count=low_stock_count,
            pending=pending,
            warranty_expiring=warranty_expiring,
            antivirus_expiring=antivirus_expiring,
            today=today,
            chart_data=chart_data,
            onboarding=onboarding,
            mttr_this_month=mttr_this_month,
            downtime_this_month=downtime_this_month,
            missing_root_cause=missing_root_cause,
        ),
    )


@router.post("/onboarding/dismiss")
def onboarding_dismiss(db: Session = Depends(get_db)):
    """Hide the first-run checklist permanently. System-wide flag — once
    any admin dismisses, the banner stays gone for everyone."""
    assignment.set_setting(db, "onboarding_dismissed", "1")
    db.commit()
    return RedirectResponse("/", status_code=303)


# --- tickets ---------------------------------------------------------------
# Status labels for chip readouts + URL fragments. Hardcoded to the 3-status
# enum because the page does its own status-meta dance ("open" group).
_STATUS_CHIP_LABEL = {
    "open":    "เปิดอยู่",
    "stalled": "งานค้าง",
    "working": "กำลังดำเนินการ",
    "done":    "เสร็จแล้ว",
}


def _build_chip_remove_url(filters: dict, omit: str) -> str:
    """URL with one filter removed. If all filters gone, force ?show=all so
    the smart default doesn't silently re-apply status=open."""
    keep = {k: v for k, v in filters.items()
            if v not in (None, "") and k != omit}
    if not keep:
        return "/tickets?show=all"
    return "/tickets?" + "&".join(
        f"{k}={urllib.parse.quote(str(v))}" for k, v in keep.items()
    )


@router.get("/tickets", response_class=HTMLResponse)
def tickets_list(
    request: Request,
    db: Session = Depends(get_db),
    status: str | None = None,
    category: str | None = None,
    priority: str | None = None,
    branch: str | None = None,
    assignee: str | None = None,   # raw query string -- the filter <select>
                                    # auto-submits "" for "no selection", and
                                    # FastAPI won't coerce "" to an int None
    q: str | None = None,
    overdue: str | None = None,    # '1' = due_date < today + status open
    asset_id: int | None = None,
    show: str | None = None,       # 'all' = bypass smart default
    page: int = 1,
):
    today = date.today()
    assignee_id = int(assignee) if assignee else None

    # Smart default — `/tickets` with no params loads the admin's triage
    # queue (open tickets) instead of "all 50 ever, including done". Click
    # the "ทั้งหมด" chip in the UI to bypass via `?show=all`.
    smart_default = False
    any_filter_set = any([status, category, priority, branch, assignee_id, q,
                          overdue, asset_id])
    if not any_filter_set and show != "all":
        status = "open"
        smart_default = True

    query = db.query(Ticket)
    if status:
        if status == "open":
            query = query.filter(Ticket.status.in_(TicketStatus.OPEN_STATES))
        else:
            query = query.filter(Ticket.status == status)
    if category:
        query = query.filter(Ticket.category == category)
    if priority:
        query = query.filter(Ticket.priority == priority)
    if branch:
        query = query.filter(Ticket.branch == branch)
    if assignee_id:
        query = query.filter(Ticket.assigned_user_id == assignee_id)
    if overdue == "1":
        query = query.filter(
            Ticket.due_date.isnot(None),
            Ticket.due_date < today,
            Ticket.status.in_(TicketStatus.OPEN_STATES),
        )
    if asset_id:
        query = query.filter(Ticket.asset_id == asset_id)
    if q:
        like = f"%{q}%"
        query = query.filter(
            or_(
                Ticket.code.ilike(like),
                Ticket.title.ilike(like),
                Ticket.description.ilike(like),
                Ticket.reporter_name.ilike(like),
            )
        )

    # Total count for the morning-triage "is it 47 or 247?" question.
    # Cheap on a flat Ticket table even at 50k+ rows.
    total_count = query.count()

    tickets, pagination = paginate(
        query.order_by(Ticket.created_at.desc()),
        page=page, per_page=50,
    )

    # Per-row urgency signal (P0 from critique): morning-triage admin sees
    # "what's urgent" without scanning each row's badges. Transient attrs
    # on the Ticket instance — template-only, not persisted.
    now_dt = datetime.now()
    for t in tickets:
        if t.created_at:
            delta_days = (now_dt.date() - t.created_at.date()).days
            t.age_days = delta_days
            if delta_days == 0:
                t.age_label = "วันนี้"
            elif delta_days == 1:
                t.age_label = "เมื่อวาน"
            elif delta_days < 7:
                t.age_label = f"{delta_days} วัน"
            else:
                t.age_label = t.created_at.strftime('%d/%m/%Y')
        else:
            t.age_days = 0
            t.age_label = ""

        # Row stripe — red for high-priority open, amber for stalled >= 2 days
        if (t.priority == Priority.HIGH
                and t.status != TicketStatus.DONE):
            t.row_urgency = "high"
        elif (t.status == TicketStatus.STALLED and t.age_days >= 2):
            t.row_urgency = "warn"
        else:
            t.row_urgency = ""

        # Overdue badge — only meaningful while ticket is still open
        t.is_overdue = bool(
            t.due_date and t.due_date < today
            and t.status in TicketStatus.OPEN_STATES
        )
        if t.is_overdue:
            t.overdue_days = (today - t.due_date).days
        else:
            t.overdue_days = 0

    staff = (
        db.query(User)
        .filter(User.is_active.is_(True), User.role.in_(UserRole.ALL))
        .order_by(User.username)
        .all()
    )
    branches = db.query(Branch).order_by(Branch.name).all()
    departments = db.query(Department).order_by(Department.name).all()

    filters = {
        "status": status, "category": category, "priority": priority,
        "branch": branch, "assignee": assignee_id, "q": q,
        "overdue": overdue, "asset_id": asset_id,
    }

    # Active-filter chips for the readout row. Skip when smart default
    # applied so admin doesn't see a "stuck" chip for state they didn't
    # consciously set.
    active_chips = []
    if not smart_default:
        if status:
            active_chips.append({
                "label": "สถานะ: " + _STATUS_CHIP_LABEL.get(status, status),
                "remove": _build_chip_remove_url(filters, "status"),
            })
        if priority:
            active_chips.append({
                "label": f"ความสำคัญ: {priority}",
                "remove": _build_chip_remove_url(filters, "priority"),
            })
        if category:
            active_chips.append({
                "label": f"หมวด: {category}",
                "remove": _build_chip_remove_url(filters, "category"),
            })
        if branch:
            active_chips.append({
                "label": f"สาขา: {branch}",
                "remove": _build_chip_remove_url(filters, "branch"),
            })
        if assignee_id:
            staff_user = next((s for s in staff if s.id == assignee_id), None)
            label = staff_user.full_name or staff_user.username if staff_user else f"#{assignee_id}"
            active_chips.append({
                "label": f"ผู้รับผิดชอบ: {label}",
                "remove": _build_chip_remove_url(filters, "assignee"),
            })
        if overdue == "1":
            active_chips.append({
                "label": "เกินกำหนด",
                "remove": _build_chip_remove_url(filters, "overdue"),
            })
        if q:
            active_chips.append({
                "label": f'ค้น: "{q}"',
                "remove": _build_chip_remove_url(filters, "q"),
            })

    return templates.TemplateResponse(
        "tickets_list.html",
        ctx(
            request,
            db,
            tickets=tickets,
            staff=staff,
            branches=branches,
            departments=departments,
            filters=filters,
            active_chips=active_chips,
            smart_default=smart_default,
            show_all=(show == "all"),
            total_count=total_count,
            pagination=pagination,
            page_query=build_query_string(filters),
        ),
    )


@router.get("/tickets/new", response_class=HTMLResponse)
def ticket_new_form(request: Request, db: Session = Depends(get_db)):
    departments = db.query(Department).order_by(Department.name).all()
    branches = db.query(Branch).filter(Branch.enabled == True).order_by(Branch.name).all()
    is_employee_session = bool(request.session.get("employee_session"))
    form_values = {}
    employee_assets = []
    if is_employee_session:
        emp = db.get(Employee, request.session.get("employee_id"))
        if not emp:
            # Row was deleted/deactivated after login -- can't self-report
            # as someone who no longer exists.
            target = _employee_login_path(request)
            request.session.clear()
            return RedirectResponse(target, status_code=303)
        form_values = {
            "reporter_employee_id": emp.id, "reporter_name": emp.name,
            "department": emp.department or "", "branch": emp.branch or "",
        }
        # Rendered straight into <select id="asset-select"> instead of
        # going through the JS /api/employees/{id}/assets fetch that
        # normally fires only after an admin picks a reporter — there's no
        # "picking" step here, the reporter is already fixed. Label
        # format mirrors api_employee_assets() exactly.
        for a in (db.query(Asset).filter(Asset.employee_id == emp.id)
                  .order_by(Asset.device_code, Asset.pc_name).all()):
            label = a.device_code or a.pc_name or a.serial_number or f"#{a.id}"
            if a.brand or a.model:
                label += f" · {(a.brand or '').strip()} {(a.model or '').strip()}".rstrip()
            if a.serial_number and a.device_code:
                label += f" · S/N {a.serial_number}"
            employee_assets.append({"id": a.id, "label": label})
    return templates.TemplateResponse(
        "ticket_new.html",
        ctx(request, db, departments=departments, branches=branches,
            form_values=form_values, form_errors={},
            employee_session=is_employee_session,
            employee_assets=employee_assets),
    )


# --- typeahead API for the "ลงชื่อผู้แจ้ง" field --------------------------
# Loaded async by ticket_new.html. Keep payload small and capped at 20 rows
# so the dropdown stays snappy even with thousands of employees.
@router.get("/api/employees/search")
def api_employee_search(
    q: str = "",
    limit: int = 20,
    db: Session = Depends(get_db),
):
    qs = db.query(Employee).filter(Employee.is_active.is_(True))
    q = (q or "").strip()
    if q:
        like = f"%{q}%"
        qs = qs.filter(or_(
            Employee.name.ilike(like),
            Employee.email.ilike(like),
            Employee.phone.ilike(like),
        ))
    rows = qs.order_by(Employee.name).limit(min(max(limit, 1), 50)).all()
    return [
        {
            "id": e.id,
            "name": e.name,
            "email": e.email or "",
            "department": e.department or "",
            "branch": e.branch or "",
        }
        for e in rows
    ]


@router.get("/api/employees/name-suggest")
def api_employee_name_suggest(
    q: str = "",
    exclude: int = 0,
    db: Session = Depends(get_db),
):
    """Typo guard for the add/edit-employee forms: as the admin types a full
    name, flag existing employees with a *similar* (not necessarily
    matching-substring) spelling so a fat-fingered re-entry of the same
    person surfaces as "did you mean" instead of silently becoming a second
    row. Uses stdlib difflib (no new dependency, dataset is a few hundred
    rows) rather than a DB trigram index."""
    import difflib
    q = (q or "").strip()
    if len(q) < 2:
        return []
    rows = (
        db.query(Employee)
        .filter(Employee.is_active.is_(True), Employee.id != exclude)
        .all()
    )
    by_name = {e.name: e for e in rows}
    close = difflib.get_close_matches(q, by_name.keys(), n=5, cutoff=0.6)
    return [
        {
            "id": by_name[n].id,
            "name": n,
            "department": by_name[n].department or "",
            "branch": by_name[n].branch or "",
        }
        for n in close
    ]


@router.get("/api/employees/{emp_id}/assets")
def api_employee_assets(emp_id: int, db: Session = Depends(get_db)):
    """Return assets belonging to a single employee — used by ticket_new
    to filter the อุปกรณ์ dropdown after the reporter is picked."""
    rows = (
        db.query(Asset)
        .filter(Asset.employee_id == emp_id)
        .order_by(Asset.device_code, Asset.pc_name)
        .all()
    )
    out = []
    for a in rows:
        label = a.device_code or a.pc_name or a.serial_number or f"#{a.id}"
        if a.brand or a.model:
            label += f" · {(a.brand or '').strip()} {(a.model or '').strip()}".rstrip()
        if a.serial_number and a.device_code:
            label += f" · S/N {a.serial_number}"
        out.append({"id": a.id, "label": label})
    return out


# F-IT-01 Thai labels for the 4 problem categories — used to auto-generate
# a title when the user leaves the "เรื่อง" field blank.
_CATEGORY_LABEL = {
    TicketCategory.NETWORK:  "Internet/Network",
    TicketCategory.HARDWARE: "Hardware",
    TicketCategory.SOFTWARE: "Software",
    TicketCategory.OTHER:    "อื่น ๆ",
}


@router.post("/tickets/new")
def ticket_new_submit(
    request: Request,
    db: Session = Depends(get_db),
    asset_id: str = Form(""),
    asset_note: str = Form(""),
    description: str = Form(""),
    category: str = Form(TicketCategory.OTHER),
    priority: str = Form(Priority.NORMAL),
    branch: str = Form(""),
    due_date: str = Form(""),
    reporter_name: str = Form(""),
    reporter_employee_id: str = Form(""),
    department: str = Form(""),
):
    # Employee self-service session: the reporter identity is NEVER taken
    # from the submitted form (that input is only `disabled` client-side,
    # which doesn't stop a tampered request) -- always re-derived from the
    # session's Employee row instead, so there's no way to file a ticket
    # under someone else's name via this path.
    is_employee_session = bool(request.session.get("employee_session"))
    employee_assets: list[dict] = []
    if is_employee_session:
        emp = db.get(Employee, request.session.get("employee_id"))
        if not emp:
            target = _employee_login_path(request)
            request.session.clear()
            return RedirectResponse(target, status_code=303)
        reporter_name = emp.name
        reporter_employee_id = str(emp.id)
        department = emp.department or ""
        branch = emp.branch or ""
        for a in (db.query(Asset).filter(Asset.employee_id == emp.id)
                  .order_by(Asset.device_code, Asset.pc_name).all()):
            label = a.device_code or a.pc_name or a.serial_number or f"#{a.id}"
            if a.brand or a.model:
                label += f" · {(a.brand or '').strip()} {(a.model or '').strip()}".rstrip()
            if a.serial_number and a.device_code:
                label += f" · S/N {a.serial_number}"
            employee_assets.append({"id": a.id, "label": label})

    # Server-side validation — defence-in-depth. Client-side `required` +
    # `minlength` catches typical usage, but requests crafted without them
    # (curl, JS-off, bot) shouldn't create a phantom ticket.
    errors: dict[str, str] = {}
    if not reporter_name.strip():
        errors["reporter_name"] = "กรุณาระบุผู้แจ้ง"
    if len(description.strip()) < 10:
        errors["description"] = "กรุณาอธิบายปัญหา (อย่างน้อย 10 ตัวอักษร)"
    parsed_due = parse_date(due_date)
    if priority == Priority.HIGH and not parsed_due:
        # Mandatory for ด่วน, matching the Telegram bot's due-date picker
        # (also no skip button there) -- the web form used to let "ด่วน"
        # through with no deadline at all.
        errors["due_date"] = "กรุณาระบุวันที่ต้องการให้เสร็จสำหรับงานด่วน"
    elif parsed_due and parsed_due < date.today():
        errors["due_date"] = "วันที่ต้องการให้เสร็จต้องไม่ใช่อดีต"
    if errors:
        departments = db.query(Department).order_by(Department.name).all()
        branches = db.query(Branch).order_by(Branch.name).all()
        return templates.TemplateResponse(
            "ticket_new.html",
            ctx(request, db, departments=departments, branches=branches,
                form_values={
                    "reporter_name": reporter_name,
                    "reporter_employee_id": reporter_employee_id,
                    "department": department, "branch": branch,
                    "asset_id": asset_id, "asset_note": asset_note,
                    "category": category, "priority": priority,
                    "due_date": due_date, "description": description,
                },
                form_errors=errors,
                employee_session=is_employee_session,
                employee_assets=employee_assets),
            status_code=400,
        )

    # Normalise the two id fields that arrive as strings (empty-form-field
    # → "" which FastAPI can't coerce to int automatically).
    asset_id_int = int(asset_id) if asset_id.strip().isdigit() else None
    reporter_emp_int = (
        int(reporter_employee_id) if reporter_employee_id.strip().isdigit() else None
    )

    # F-IT-01 has no "title" field — derive one for the list view from
    # the first line of *description* (not the asset-note prefix below),
    # capped at 80 chars. Fallback to category label when blank.
    desc_clean = description.strip()
    desc_head = desc_clean.splitlines()[0] if desc_clean else ""
    cat_label = _CATEGORY_LABEL.get(category, category)
    final_title = desc_head[:80] if desc_head else f"แจ้งปัญหา {cat_label}"

    # If the reporter picked "อื่น ๆ (ระบุเอง)" for the asset and typed
    # something into asset_note, prepend it to the description body so the
    # context is captured even without an Asset row to link to.
    desc_body = desc_clean
    note = asset_note.strip()
    if note:
        desc_body = f"[อุปกรณ์: {note}]\n{desc_body}" if desc_body else f"[อุปกรณ์: {note}]"

    ticket = Ticket(
        code=gen_ticket_code(db, settings.ticket_prefix),
        asset_id=asset_id_int,
        employee_id=reporter_emp_int,
        title=final_title,
        description=desc_body or None,
        category=category,
        priority=priority,
        branch=branch.strip() or None,
        due_date=parse_date(due_date),
        reporter_name=reporter_name.strip() or None,
        department=department.strip() or None,
        status=TicketStatus.STALLED,
    )
    db.add(ticket)
    db.flush()
    actor = request.session.get("user") or (f"{reporter_name} (self-service)" if is_employee_session else "web")
    assignment.add_event(db, ticket, EventType.CREATED,
                         actor=actor,
                         note=f"Ticket created via dashboard ({ticket.code})")
    assigned = assignment.assign_new_ticket(db, ticket)   # apply intake policy
    # Mirror notifications across web + Telegram (per user request):
    # this fires web_notify for pool admins AND Telegram outbox to whoever
    # has linked their bot. assign_new_ticket already handled the assignee
    # web_notify path; this fills in the Telegram + pool-mode gap.
    from .. import telegram_bot
    telegram_bot._enqueue_new_ticket_admin_pings(db, ticket, assigned)
    db.commit()
    # Employee self-service (QR or Staff login alike): log out immediately
    # after a successful submit (not just bounce back to a blank
    # /tickets/new still logged in) -- this is very often a shared/walk-up
    # device, not a personal phone, so the session shouldn't outlive the
    # one report it was scanned/logged in for. Without this, the next
    # person to use the same device can't even reach a fresh login screen
    # until this session times out or someone remembers to tap
    # "ออกจากระบบ" (see /login-qr's own redirect-away when an
    # employee_session is already active).
    if is_employee_session:
        target = _employee_login_path(request)
        request.session.clear()
        return RedirectResponse(
            f"{target}?msg=แจ้งปัญหา {ticket.code} เรียบร้อยแล้ว ทีม IT จะดำเนินการต่อไป&kind=success",
            status_code=303,
        )
    return RedirectResponse(f"/tickets/{ticket.id}?msg=สร้างใบงานเรียบร้อย&kind=success",
                            status_code=303)


# Allow-listed field -> Column map for /api/tickets/field-suggest, same
# "never let a client-supplied name pick an arbitrary column" boundary as
# print_templates.FIELD_CATALOG.
_TICKET_TEXT_SUGGEST_FIELDS = {
    "root_cause": Ticket.root_cause,
    "preventive_action": Ticket.preventive_action,
    "spare_parts": Ticket.spare_parts,
}


def _like_escape(s: str) -> str:
    """Escape LIKE/ILIKE wildcards so a literal `%`/`_` in a technician's
    typed query (e.g. a root cause genuinely containing "50%") searches
    for that literal text instead of being treated as a wildcard."""
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@router.get("/api/tickets/field-suggest")
def api_ticket_field_suggest(field: str = "", q: str = "", db: Session = Depends(get_db)):
    """Live search-as-you-type suggestions for the resolve form's
    สาเหตุที่แท้จริง / การป้องกันไม่ให้เกิดซ้ำ / อะไหล่-วัสดุที่ใช้ fields.

    Searches the FULL history of previously-typed values via a case-
    insensitive substring match in SQL (`ILIKE`/`LIKE`, portable across
    every dialect this app supports via SQLAlchemy's `.ilike()`), not a
    fixed top-N list preloaded once per page load -- a technician typing
    "ใบพัด" should find every past phrasing containing it (e.g. both "ใบพัด
    ใหม่" and "ซื้อใบพัดลมใหม่"), not only whichever ones happened to be
    common enough to make a capped top-30 list. That's what actually helps
    reduce near-duplicate phrasing showing up as separate lines in reports
    — the old version's list could only ever surface the 30 most frequent
    values, so a real but less common prior phrasing was invisible to the
    suggest box precisely when it would have mattered most.

    Deliberately a plain substring scan, not full-text/trigram search —
    this app's realistic data volume (one org's IATF repair history) makes
    a `WHERE col ILIKE '%...%'` scan over the tickets table fast with no
    new index or DB extension needed; revisit only if a real deployment's
    row count ever makes this measurably slow. Results are ranked by how
    often that exact value recurs (most-used phrasing first), same
    "shared team fact, ranked by frequency" precedent the old preloaded
    list already used."""
    col = _TICKET_TEXT_SUGGEST_FIELDS.get(field)
    if col is None:
        return []
    q = (q or "").strip()
    query = db.query(col, func.count(Ticket.id)).filter(col.isnot(None), col != "")
    if q:
        query = query.filter(col.ilike(f"%{_like_escape(q)}%", escape="\\"))
    # Capped at 100 -- keeps the dropdown from turning into an unreadable
    # wall of matches on a very broad query, while still searching the
    # whole history (not just a top-N preload) to find them in the first
    # place.
    rows = query.group_by(col).order_by(func.count(Ticket.id).desc()).limit(100).all()
    return [v for v, _ in rows]


# Allow-listed field -> Column map for /api/assets/field-suggest -- same
# boundary as _TICKET_TEXT_SUGGEST_FIELDS above. Deliberately excludes
# serial_number and pc_name: those are meant to be unique per machine, so
# suggesting a previously-typed value would be actively misleading, not
# helpful. asset_type/status have their own dedicated pickers (see the
# AssetTypeOption / AssetStatus dropdowns) and don't belong here either.
_ASSET_TEXT_SUGGEST_FIELDS = {
    "brand": Asset.brand,
    "model": Asset.model,
    "cpu": Asset.cpu,
    "cpu_gen": Asset.cpu_gen,
    "ram": Asset.ram,
    "storage_type": Asset.storage_type,
    "storage_capacity": Asset.storage_capacity,
    "os": Asset.os,
}


@router.get("/api/assets/field-suggest")
def api_asset_field_suggest(field: str = "", q: str = "", db: Session = Depends(get_db)):
    """Live search-as-you-type suggestions for the manually-typed hardware
    fields on /assets/new (see asset_form.html's collector_touched flag --
    these fields are only ever free-text when creating a brand-new asset by
    hand, e.g. a printer/monitor/phone the collector can never sync).

    Same shape as api_ticket_field_suggest() above, on purpose -- this is
    the one scalable search pattern this app standardizes on: a debounced,
    server-side ILIKE scan over the FULL column history (never a fixed
    preloaded list, which is what makes it stay fast as the table grows --
    each request only ever touches rows matching what's currently typed),
    ranked by how often that exact value recurs, capped at 100 results.
    Free typing something that matches nothing is always still accepted;
    this only ever suggests, never locks the field to a picked value. The
    goal is the same as the ticket root-cause version: catch two techs
    typing the same hardware detail with slightly different spelling
    (e.g. "SSD" vs "ssd" vs "M.2 SSD") before it becomes two separate,
    hard-to-reconcile strings in the inventory."""
    col = _ASSET_TEXT_SUGGEST_FIELDS.get(field)
    if col is None:
        return []
    q = (q or "").strip()
    query = db.query(col, func.count(Asset.id)).filter(col.isnot(None), col != "")
    if q:
        query = query.filter(col.ilike(f"%{_like_escape(q)}%", escape="\\"))
    rows = query.group_by(col).order_by(func.count(Asset.id).desc()).limit(100).all()
    return [v for v, _ in rows]


# Allow-listed field -> Column map for /api/consumables/field-suggest -- same
# boundary as the two maps above. Migrated 2026-09-25 off the old
# "one full SELECT DISTINCT over the whole table, preloaded once per page
# render, filtered client-side" pattern (see CLAUDE.md's search-unification
# write-up) -- that version had no ranking and no cap, so it would only get
# slower and noisier as the catalog grows; this is the same scalable,
# frequency-ranked, debounced live query every other suggest field in this
# app now uses.
_CONSUMABLE_TEXT_SUGGEST_FIELDS = {
    "name": Consumable.name,
    "brand": Consumable.brand,
    "model": Consumable.model,
    "unit": Consumable.unit,
}


@router.get("/api/consumables/field-suggest")
def api_consumable_field_suggest(field: str = "", q: str = "", db: Session = Depends(get_db)):
    """Live search-as-you-type suggestions for the "เพิ่มรายการวัสดุสิ้นเปลือง"
    modal's name/brand/model/unit fields -- same shape and reasoning as
    api_asset_field_suggest() / api_ticket_field_suggest() above."""
    col = _CONSUMABLE_TEXT_SUGGEST_FIELDS.get(field)
    if col is None:
        return []
    q = (q or "").strip()
    query = db.query(col, func.count(Consumable.id)).filter(col.isnot(None), col != "")
    if q:
        query = query.filter(col.ilike(f"%{_like_escape(q)}%", escape="\\"))
    rows = query.group_by(col).order_by(func.count(Consumable.id).desc()).limit(100).all()
    return [v for v, _ in rows]


@router.get("/tickets/{ticket_id}", response_class=HTMLResponse)
def ticket_detail(ticket_id: int, request: Request, db: Session = Depends(get_db),
                  view: str = ""):
    """`?view=1` (the "ดู" eye-icon link on /tickets and the recent-tickets
    widget) renders this same page in a read-only mode -- every form on it
    is wrapped in a `<fieldset disabled>` in the template, so a quick
    "peek" at a ticket can never accidentally mutate it. The "รหัส" code
    link and every other entry point omit `?view=1` and stay fully
    interactive, unchanged."""
    view_only = bool(view)
    ticket = db.get(Ticket, ticket_id)
    if not ticket:
        return RedirectResponse("/tickets?msg=ไม่พบใบงาน&kind=danger", status_code=303)
    assignment.mark_notifications_read_by_link(
        db, request.session.get("user_id"), f"/tickets/{ticket_id}",
    )
    db.commit()
    staff = (
        db.query(User)
        .filter(User.is_active.is_(True), User.role.in_(UserRole.ALL))
        .order_by(User.username)
        .all()
    )
    me = db.get(User, request.session.get("user_id"))
    # Root cause / preventive action / spare parts suggestions are now a
    # live search against the full history via /api/tickets/field-suggest
    # (see that route's docstring) -- no preload needed here anymore.
    # Flags a comment left by a supervisor (หัวหน้า) vs a regular admin in
    # the history feed below — reuses the `staff` list already queried
    # above instead of a second DB round trip.
    supervisor_usernames = {u.username for u in staff if u.role == UserRole.SUPERVISOR}
    ticket_result_options = (
        db.query(TicketResultOption)
        .filter(TicketResultOption.enabled.is_(True))
        .order_by(TicketResultOption.sort_order, TicketResultOption.id).all()
    )
    # The AI Mode similar-cases panel lives here now, not on ticket_new.html
    # -- see CLAUDE.md "AI Mode 'แผงเคสที่คล้ายกัน' panel moves from
    # /tickets/new to /tickets/{id}". Staff-only is already guaranteed
    # structurally (an employee_session/QR/Staff-role reporter can never
    # reach /tickets/{id} at all), so this only re-checks the same
    # AI-configured gate ticket_new.html used to.
    ai_mode_available = runtime_config.ai_config(db)["enabled"]
    # "ผู้ตรวจสอบ" -- org-wide default, or this ticket's own override if a
    # Manager has set one (see CLAUDE.md "'ผู้ตรวจสอบ' -- org-wide default
    # + per-ticket override"). Same resolver the print routes use, so the
    # name shown here always matches what actually prints.
    verifier = _resolve_ticket_verifier(db, ticket)
    return templates.TemplateResponse(
        "ticket_detail.html",
        ctx(request, db, ticket=ticket, staff=staff,
            ticket_result_options=ticket_result_options,
            TICKET_RESULT_LABELS=_ticket_result_labels(db),
            verifier_name=(verifier.full_name or verifier.username) if verifier else "",
            verifier_id=verifier.id if verifier else None,
            verifier_has_signature=bool(verifier and verifier.signature),
            supervisor_usernames=supervisor_usernames,
            can_transfer_tickets=_can_transfer_tickets(me),
            can_view_timeline=_can_view_timeline(me),
            ai_mode_available=ai_mode_available,
            view_only=view_only),
    )


@router.get("/tickets/{ticket_id}/print", response_class=HTMLResponse)
def ticket_print(ticket_id: int, request: Request, db: Session = Depends(get_db)):
    """Render the ticket as a paper-equivalent of form F-IT-01, unless an
    org has uploaded and activated its own Print Template Designer
    template -- in which case that one is used instead (see CLAUDE.md
    "Print template designer"). Uses the browser's native Print to PDF for
    the built-in form / coordinate-mode custom templates; a cell-mode
    (Excel-sourced) custom template downloads a filled .xlsx instead, since
    window.print() doesn't apply to a spreadsheet file.
    """
    ticket = db.get(Ticket, ticket_id)
    if not ticket:
        return RedirectResponse("/tickets?msg=ไม่พบใบงาน&kind=danger", status_code=303)
    active_tpl = db.query(PrintTemplate).filter(PrintTemplate.is_active == True).first()
    if active_tpl:
        return _render_print_template(request, db, active_tpl, ticket)
    verifier = _resolve_ticket_verifier(db, ticket)
    return templates.TemplateResponse(
        "ticket_print.html",
        ctx(request, db, ticket=ticket, form_effective_date="6 มกราคม 2564",
            TICKET_RESULT_LABELS=_ticket_result_labels(db), verifier=verifier),
    )


@router.post("/tickets/{ticket_id}/assign")
def ticket_assign(
    ticket_id: int, request: Request, db: Session = Depends(get_db),
    staff_id: int = Form(...),
):
    # Manually picking who handles a ticket is หัวหน้า-only by default (unlike
    # /claim, which any admin can use to self-pull from the pool), but a
    # supervisor can broaden it to a specific admin via can_transfer_tickets
    # -- see CLAUDE.md "Ticket transfer + timeline-visibility permissions".
    me = db.get(User, request.session.get("user_id"))
    if not _can_transfer_tickets(me):
        from fastapi import HTTPException
        raise HTTPException(status_code=403,
                            detail="หน้านี้สำหรับหัวหน้าเท่านั้น")
    ticket = db.get(Ticket, ticket_id)
    target = db.get(User, staff_id)
    if not ticket or not target:
        return flash(f"/tickets/{ticket_id}", "ไม่พบใบงานหรือผู้รับผิดชอบ", "danger")
    assignment.reassign_ticket(db, ticket, target,
                               by=request.session.get("user", "web"))
    db.commit()
    return flash(f"/tickets/{ticket_id}", f"มอบหมายให้ {target.full_name or target.username} แล้ว")


@router.post("/tickets/{ticket_id}/claim")
def ticket_claim(ticket_id: int, request: Request, db: Session = Depends(get_db)):
    """Self-service "รับงาน" -- an admin claims a still-unassigned ticket
    for themselves, e.g. from the bell notification's quick-claim button.
    Always claims for the logged-in user; no target picker like /assign."""
    ticket = db.get(Ticket, ticket_id)
    me = db.get(User, request.session.get("user_id"))
    if not ticket or not me:
        return flash("/notifications", "ไม่พบใบงานหรือผู้ใช้งาน", "danger")
    try:
        assignment.claim_ticket(db, ticket, me)
    except ValueError:
        db.rollback()
        return flash(f"/tickets/{ticket_id}", "งานนี้มีคนรับไปแล้ว", "warning")
    db.commit()
    return flash(f"/tickets/{ticket_id}", "รับงานเรียบร้อยแล้ว")


@router.post("/tickets/{ticket_id}/status")
def ticket_status(
    ticket_id: int, request: Request, db: Session = Depends(get_db),
    status: str = Form(...), note: str = Form(""),
):
    """Manual status override -- STALLED/WORKING only (TicketStatus.OPEN_STATES),
    never DONE. DONE is only ever reachable through ticket_resolve()'s
    "บันทึกและปิดงาน" action now, so every closed ticket always has a
    recorded result (and, if the option requires it, Root Cause/Preventive
    Action) -- see CLAUDE.md's ticket-result redesign write-up. Since the
    2026-09-10 status-merge (see CLAUDE.md "'เปลี่ยนสถานะ' merged into the
    resolve form"), the only UI that still posts here is the "เปิดงาน
    อีกครั้ง" (reopen) button shown on ticket_detail.html when the ticket is
    already DONE -- routed at `status=working`. The route itself still
    accepts either OPEN_STATES value (kept broad on purpose in case a
    future caller needs it), it's only the *template* that stopped
    offering a manual STALLED/WORKING picker."""
    ticket = db.get(Ticket, ticket_id)
    if not ticket or status not in TicketStatus.OPEN_STATES:
        return flash(f"/tickets/{ticket_id}", "สถานะไม่ถูกต้อง", "danger")
    assignment.change_status(db, ticket, status,
                             by=request.session.get("user", "web"),
                             note=note.strip() or None)
    db.commit()
    return flash(f"/tickets/{ticket_id}", "อัปเดตสถานะแล้ว")


@router.post("/tickets/{ticket_id}/note")
def ticket_note(
    ticket_id: int, request: Request, db: Session = Depends(get_db),
    note: str = Form(...),
):
    ticket = db.get(Ticket, ticket_id)
    if not ticket or not note.strip():
        return flash(f"/tickets/{ticket_id}", "ไม่มีข้อความ", "danger")
    assignment.add_event(db, ticket, EventType.COMMENT,
                         actor=request.session.get("user", "web"),
                         note=note.strip())
    db.commit()
    return flash(f"/tickets/{ticket_id}", "บันทึกความเห็นแล้ว")


@router.post("/tickets/{ticket_id}/resolve")
def ticket_resolve(
    ticket_id: int, request: Request, db: Session = Depends(get_db),
    action: str = Form("save_and_close"),
    resolution: str = Form(""), result: str = Form(""),
    root_cause: str = Form(""), preventive_action: str = Form(""),
    spare_parts: str = Form(""),
):
    """Two actions from one form (see CLAUDE.md's ticket-result redesign):
    `save` records progress without closing (e.g. "ส่งซ่อมเพื่อประเมินราคา
    อะไหล่ก่อน" the moment a "รออะไหล่" ticket goes out, before the real
    cause is even known yet) and never requires Root Cause/Preventive
    Action regardless of the chosen option; `save_and_close` is the
    original resolve behavior, gated by the chosen TicketResultOption's
    own `requires_root_cause` flag instead of a hardcoded DUPLICATE check.

    `verified_by`/`verified_by_user_id` are never touched here at all --
    "ผู้ตรวจสอบ" is resolved separately (org-wide default, or a Manager's
    explicit per-ticket override via `POST /tickets/{id}/verifier`), not
    tied to whoever happens to submit this form. See CLAUDE.md
    "'ผู้ตรวจสอบ' -- org-wide default + per-ticket override".
    """
    ticket = db.get(Ticket, ticket_id)
    if not ticket:
        return flash(f"/tickets/{ticket_id}", "ไม่พบใบงาน", "danger")
    if action not in ("save", "save_and_close"):
        return flash(f"/tickets/{ticket_id}", "คำสั่งไม่ถูกต้อง", "danger")
    is_closing = action == "save_and_close"
    me = db.get(User, request.session.get("user_id"))

    option = db.query(TicketResultOption).filter(
        TicketResultOption.value == result, TicketResultOption.enabled.is_(True),
    ).first()
    if not option:
        return flash(f"/tickets/{ticket_id}", "กรุณาเลือกผลการแก้ไข", "danger")
    # Both actions are gated by the selected option's own flag (reintroduced
    # 2026-09-17 for "บันทึกและปิดงาน" -- see CLAUDE.md "'บันทึกและปิดงาน'
    # checkbox reintroduced"). The seeded TicketResult.DONE option always
    # has allow_save_and_close forced True server-side (see
    # options_ticket_result_edit()), so there's always at least one option
    # that can genuinely close a ticket -- never trust the client-side
    # disabled button alone, same as every other dual-gated action here.
    if not is_closing and not option.allow_save:
        return flash(f"/tickets/{ticket_id}",
                     f"ตัวเลือก '{option.name}' ไม่รองรับปุ่มบันทึก", "danger")
    if is_closing and not option.allow_save_and_close:
        return flash(f"/tickets/{ticket_id}",
                     f"ตัวเลือก '{option.name}' ไม่รองรับปุ่มบันทึกและปิดงาน", "danger")
    # Root Cause/Preventive Action are only ever required at the moment a
    # ticket actually closes -- "บันทึก" is explicitly for jotting progress
    # before the real cause is known yet, so it never requires them, no
    # matter which option is selected.
    if is_closing and option.requires_root_cause:
        if not root_cause.strip():
            return flash(f"/tickets/{ticket_id}?highlight=root_cause", "กรุณาระบุสาเหตุที่แท้จริง (Root Cause)", "danger")
        if not preventive_action.strip():
            return flash(f"/tickets/{ticket_id}?highlight=preventive_action", "กรุณาระบุการป้องกันไม่ให้เกิดซ้ำ", "danger")

    ticket.result = result

    if option.value == TicketResult.DUPLICATE:
        # งานซ้ำ: ไม่บันทึก IATF และไม่คำนวณเวลา -- unchanged special case,
        # regardless of action (a duplicate never has a real downtime to
        # measure even mid-way through).
        ticket.resolution = resolution.strip() or "งานซ้ำ"
        ticket.downtime_minutes = None
    else:
        ticket.resolution = resolution.strip() or None
        ticket.root_cause = root_cause.strip() or None
        ticket.preventive_action = preventive_action.strip() or None
        ticket.spare_parts = spare_parts.strip() or None
        if is_closing and ticket.created_at:
            # Always the real elapsed time from report to actual close --
            # a due_date is an SLA target, not a stand-in for when the
            # equipment was actually back up. Using the due date here used
            # to report a ticket closed in minutes as tens of hours of
            # "downtime" whenever it had a due_date in the future. Never
            # computed on a non-closing "save" -- the ticket isn't done yet.
            elapsed = datetime.now() - ticket.created_at
            ticket.downtime_minutes = max(0, int(elapsed.total_seconds() / 60))

    # Append-only log of this submit -- a new row every time, never
    # overwriting a prior entry, so a "รออะไหล่" entry and a later
    # "เสร็จสิ้น" entry both stay visible side by side in the "ผลการแก้ไข"
    # card instead of one silently replacing the other (see CLAUDE.md
    # "TicketResolutionLog"). `Ticket.resolution` above still holds just
    # the latest text, for print/Telegram/AI indexing, which only ever
    # want the current snapshot.
    db.add(TicketResolutionLog(
        ticket=ticket, action=action, result=result,
        resolution=resolution.strip() or None,
        actor=request.session.get("user", "web"),
    ))

    # Whoever submits either action becomes responsible for the ticket if
    # nobody is yet -- prevents a ticket someone is clearly, actively
    # working on (they just filled out this very form) from still showing
    # as unclaimed in the Manual Queue pool, which is exactly what would
    # happen if a technician opened an unclaimed ticket straight from its
    # detail page and resolved it without ever pressing "รับงาน" first.
    if not ticket.assigned_user_id and me:
        assignment.claim_ticket(db, ticket, me)

    # "บันทึก" (non-closing) now sets WORKING, not STALLED (reversed
    # 2026-09-10 -- see CLAUDE.md "'เปลี่ยนสถานะ' merged into the resolve
    # form"): recording progress on a ticket you're actively handling is
    # "in progress", not "back in the unclaimed pool" -- the same
    # In Progress/Open distinction common ITSM tools (ServiceNow, Jira
    # Service Management, Zendesk) already draw. STALLED is now only ever
    # reached automatically, for a brand-new ticket nobody has claimed yet.
    new_status = TicketStatus.DONE if is_closing else TicketStatus.WORKING
    assignment.change_status(db, ticket, new_status,
                             by=request.session.get("user", "web"),
                             note=ticket.resolution)
    db.commit()

    if is_closing:
        # AI Mode: feed this resolved ticket into the similar-case
        # knowledge base (index_resolved_ticket itself checks the option's
        # include_in_ai flag). Runs after the ticket's own commit so a
        # flaky AI provider can never block or roll back the actual resolve.
        try:
            knowledge.index_resolved_ticket(db, ticket)
        except Exception:
            logging.getLogger("uvicorn.error").exception(
                "ai knowledge indexing failed for ticket %s", ticket.code)
        # Back to the ticket list (not this same ticket's detail page) --
        # once it's resolved and closed there's nothing more to do here.
        return flash("/tickets", "บันทึกผลการแก้ไขแล้ว")

    return flash(f"/tickets/{ticket_id}", "บันทึกข้อมูลแล้ว (ยังไม่ปิดงาน)")


@router.post("/tickets/{ticket_id}/verifier")
def ticket_set_verifier_self(ticket_id: int, request: Request, db: Session = Depends(get_db)):
    """Manager-only per-ticket override: "ตั้งผู้ตรวจสอบเป็นตัวเอง" -- sets
    THIS ticket's "ผู้ตรวจสอบ" to whichever Manager clicks the button,
    immediately (independent of the resolve form), overriding the org-wide
    KEY_VERIFIER_SIGNATURE_USER_ID default for this one ticket. Logged as
    a TicketEvent so there's an audit trail of who changed it and when --
    see CLAUDE.md "'ผู้ตรวจสอบ' -- org-wide default + per-ticket override"."""
    me = db.get(User, request.session.get("user_id"))
    if not me or me.role != UserRole.SUPERVISOR:
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="หน้านี้สำหรับหัวหน้าเท่านั้น")
    ticket = db.get(Ticket, ticket_id)
    if not ticket:
        return flash(f"/tickets/{ticket_id}", "ไม่พบใบงาน", "danger")
    name = me.full_name or me.username
    ticket.verified_by_user_id = me.id
    ticket.verified_by = name
    assignment.add_event(db, ticket, EventType.VERIFIER_CHANGED, actor=name,
                         note=f"เปลี่ยนผู้ตรวจสอบเป็น {name}")
    db.commit()
    return flash(f"/tickets/{ticket_id}", "ตั้งผู้ตรวจสอบเรียบร้อยแล้ว")


@router.post("/tickets/{ticket_id}/resolution-log/{log_id}/edit")
def ticket_resolution_log_edit(
    ticket_id: int, log_id: int, request: Request, db: Session = Depends(get_db),
    resolution: str = Form(""), reason: str = Form(""),
):
    """Manager-only correction of an already-recorded resolution-log entry.

    An Admin sees every entry read-only -- only a supervisor (Manager) can
    change what one says after the fact, and doing so never destroys the
    prior wording: it's pushed onto TicketResolutionLog.revisions first, so
    anyone can still open and read exactly what the entry said before this
    edit, and by whom. A reason is mandatory whenever the text is actually
    being changed -- the whole point of keeping this a real audit trail is
    knowing *why* an already-recorded entry was corrected, not just that
    it was.
    """
    require_supervisor(request, db)
    log = db.get(TicketResolutionLog, log_id)
    if not log or log.ticket_id != ticket_id:
        return flash(f"/tickets/{ticket_id}", "ไม่พบรายการบันทึก", "danger")

    new_text = resolution.strip() or None
    if new_text != log.resolution:
        if not reason.strip():
            return flash(f"/tickets/{ticket_id}", "กรุณาระบุเหตุผลในการแก้ไข", "danger")
        db.add(TicketResolutionLogRevision(
            log=log, resolution=log.resolution, reason=reason.strip(),
            edited_by=request.session.get("user", "web"),
        ))
        log.resolution = new_text
        log.edited_by = request.session.get("user", "web")
        log.edited_at = datetime.now()
        log.edit_reason = reason.strip()
        db.commit()
    return flash(f"/tickets/{ticket_id}", "แก้ไขบันทึกแล้ว")


# --- reports ---------------------------------------------------------------
def _report_period(
    date_from: str | None, date_to: str | None,
    month: int | None, year: int | None, today: date,
) -> tuple[datetime, datetime, str, int | None, int | None]:
    """Return (period_start, period_end, label, month, year)."""
    months_th = ["", "มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม",
                 "มิถุนายน", "กรกฎาคม", "สิงหาคม", "กันยายน", "ตุลาคม",
                 "พฤศจิกายน", "ธันวาคม"]
    if date_from or date_to:
        ps = datetime.fromisoformat(date_from) if date_from else datetime(today.year, 1, 1)
        pe_d = date.fromisoformat(date_to) if date_to else today
        pe = datetime(pe_d.year, pe_d.month, pe_d.day) + timedelta(days=1)
        label = f"{date_from or '—'} ถึง {date_to or str(today)}"
        return ps, pe, label, None, None
    m = month or today.month
    y = year or today.year
    ps = datetime(y, m, 1)
    pe = datetime(y + 1, 1, 1) if m == 12 else datetime(y, m + 1, 1)
    return ps, pe, f"{months_th[m]} {y + 543}", m, y


def _previous_report_period(
    period_start: datetime, period_end: datetime, month: int | None, year: int | None,
) -> tuple[datetime, datetime]:
    """The comparison window shown as "เทียบกับช่วงก่อนหน้า" on the report.
    Month mode compares against the actual previous calendar month (what an
    admin means by "last month", not just an equal-length window, since
    months don't all have the same day count); date-range mode has no
    named "previous month" to fall back to, so it uses an equal-duration
    window immediately before the selected range instead."""
    if month and year:
        pm, py = (12, year - 1) if month == 1 else (month - 1, year)
        ps = datetime(py, pm, 1)
        pe = datetime(py + 1, 1, 1) if pm == 12 else datetime(py, pm + 1, 1)
        return ps, pe
    duration = period_end - period_start
    return period_start - duration, period_start


def _report_summary_text(
    label_period: str, selected_branch: str, total: int, done_count: int,
    mttr_minutes: int | None, missing_root_cause: int,
) -> str:
    """The "บทสรุปผู้บริหาร" paragraph at the top of the printed report --
    plain-language sentences instead of only tiles/tables, so the report
    reads as an actual written summary rather than a raw stats dump."""
    scope = f" ที่สาขา{selected_branch}" if selected_branch else ""
    if total == 0:
        return f"ไม่มีใบแจ้งซ่อมในช่วง{label_period}{scope}"
    done_pct = round(done_count / total * 100)
    parts = [f"ในช่วง{label_period}{scope} มีใบแจ้งซ่อมทั้งหมด {total} ใบ ปิดงานแล้ว {done_count} ใบ ({done_pct}%)"]
    if mttr_minutes is not None:
        mttr_text = (f"{mttr_minutes // 60} ชั่วโมง {mttr_minutes % 60} นาที"
                     if mttr_minutes >= 60 else f"{mttr_minutes} นาที")
        parts.append(f"เวลาซ่อมเฉลี่ย (MTTR) {mttr_text}")
    if missing_root_cause > 0:
        parts.append(f"มีใบงานที่ปิดแล้วแต่ยังไม่ระบุสาเหตุ {missing_root_cause} ใบ")
    return " ".join(parts)


def _pct_change(current: float, previous: float, lower_is_better: bool = False) -> dict:
    """A "เทียบกับช่วงก่อนหน้า" badge for one KPI. `lower_is_better` colors a
    decrease green (e.g. MTTR, downtime, missing-root-cause count) instead
    of the default neutral grey used for plain volume metrics (total
    tickets, closed count) where "more" or "less" isn't inherently good or
    bad on its own."""
    if not previous:
        return {"text": None if not current else "ช่วงก่อนหน้าไม่มีข้อมูลเทียบ", "css": "text-muted"}
    pct = round((current - previous) / previous * 100)
    if pct == 0:
        return {"text": "เท่าช่วงก่อนหน้า", "css": "text-muted"}
    arrow = "▲" if pct > 0 else "▼"
    text = f"{arrow} {abs(pct)}% จากช่วงก่อนหน้า"
    if not lower_is_better:
        css = "text-muted"
    else:
        css = "text-danger" if pct > 0 else "text-success"
    return {"text": text, "css": css}


# Category has no admin-managed label table (unlike TicketResultOption) --
# a fixed 4-value enum, so one shared dict here beats redeclaring it at
# every call site. Shared by report_tickets()'s "สรุปตามหมวดหมู่" breakdown
# and report_tickets_export()'s per-row category column.
_TICKET_CATEGORY_LABELS = {
    TicketCategory.NETWORK: "อินเทอร์เน็ต / เครือข่าย",
    TicketCategory.HARDWARE: "ฮาร์ดแวร์",
    TicketCategory.SOFTWARE: "ซอฟต์แวร์",
    TicketCategory.OTHER: "อื่น ๆ",
}


def _report_tickets_query(
    db: Session, date_from: str | None, date_to: str | None,
    month: int | None, year: int | None, branch: str | None, today: date,
) -> dict:
    """Resolves the period + branch filter and runs the one ticket-list
    query both `/reports/tickets` (the on-screen detail table) and
    `/reports/tickets/export.xlsx` (the tabular download) need — factored
    out so the two can never quietly diverge on what "the current filter"
    actually means."""
    period_start, period_end, label_period, month, year = _report_period(
        date_from, date_to, month, year, today
    )
    all_branches = db.query(Branch).order_by(Branch.name).all()
    # Validate branch param against DB values; ignore if not found
    selected_branch = branch if branch and any(b.name == branch for b in all_branches) else ""
    q = db.query(Ticket).filter(Ticket.created_at >= period_start, Ticket.created_at < period_end)
    if selected_branch:
        q = q.filter(Ticket.branch == selected_branch)
    tickets = q.order_by(Ticket.created_at.asc()).all()
    return {
        "period_start": period_start, "period_end": period_end, "label_period": label_period,
        "month": month, "year": year, "all_branches": all_branches,
        "selected_branch": selected_branch, "tickets": tickets,
    }


@router.get("/reports/tickets", response_class=HTMLResponse)
def report_tickets(
    request: Request, db: Session = Depends(get_db),
    date_from: str | None = None, date_to: str | None = None,
    month: int | None = None, year: int | None = None,
    branch: str | None = None,
):
    today = date.today()
    months_th = ["", "มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม",
                 "มิถุนายน", "กรกฎาคม", "สิงหาคม", "กันยายน", "ตุลาคม",
                 "พฤศจิกายน", "ธันวาคม"]
    qr = _report_tickets_query(db, date_from, date_to, month, year, branch, today)
    period_start, period_end, label_period = qr["period_start"], qr["period_end"], qr["label_period"]
    month, year = qr["month"], qr["year"]
    all_branches, selected_branch = qr["all_branches"], qr["selected_branch"]
    tickets_in_period = qr["tickets"]

    def _period_filter(q, ps=period_start, pe=period_end):
        q = q.filter(Ticket.created_at >= ps, Ticket.created_at < pe)
        if selected_branch:
            q = q.filter(Ticket.branch == selected_branch)
        return q

    mttr_excluded = _mttr_excluded_result_values(db)
    root_cause_excluded = _root_cause_excluded_result_values(db)
    _elapsed_seconds = _elapsed_seconds_expr(db, Ticket.created_at, Ticket.resolved_at)

    def _report_kpis(ps: datetime, pe: datetime) -> dict:
        """The headline numbers for one period (current or previous) --
        factored out so "เทียบกับช่วงก่อนหน้า" runs the exact same
        aggregation logic twice instead of a second, easy-to-drift copy."""
        total_ = _period_filter(db.query(func.count(Ticket.id)), ps, pe).scalar() or 0
        done_ = _period_filter(
            db.query(func.count(Ticket.id)), ps, pe
        ).filter(Ticket.status == TicketStatus.DONE).scalar() or 0
        # MTTR = avg(resolved_at - created_at) in seconds. Results with
        # count_in_mttr=False (TicketResultOption, e.g. "งานซ้ำ") are
        # excluded. Portable across MySQL/Postgres via _elapsed_seconds_expr().
        mttr_seconds_ = _period_filter(
            db.query(func.avg(_elapsed_seconds)), ps, pe
        ).filter(
            Ticket.status == TicketStatus.DONE,
            Ticket.resolved_at.isnot(None),
            Ticket.result.notin_(mttr_excluded),
        ).scalar()
        # total_downtime: duplicates have NULL downtime_minutes so they're
        # excluded by SUM naturally.
        downtime_ = int(_period_filter(
            db.query(func.coalesce(func.sum(Ticket.downtime_minutes), 0)), ps, pe
        ).scalar() or 0)
        missing_rc_ = _period_filter(
            db.query(func.count(Ticket.id)), ps, pe
        ).filter(
            Ticket.status == TicketStatus.DONE,
            Ticket.root_cause.is_(None),
            Ticket.result.notin_(root_cause_excluded),
        ).scalar() or 0
        return {
            "total": total_, "done_count": done_,
            "mttr_minutes": round(mttr_seconds_ / 60) if mttr_seconds_ else None,
            "total_downtime": downtime_, "missing_root_cause": missing_rc_,
        }

    current_kpis = _report_kpis(period_start, period_end)
    total = current_kpis["total"]
    done_count = current_kpis["done_count"]
    mttr_minutes = current_kpis["mttr_minutes"]
    total_downtime = current_kpis["total_downtime"]
    missing_root_cause = current_kpis["missing_root_cause"]

    prev_start, prev_end = _previous_report_period(period_start, period_end, month, year)
    prev_kpis = _report_kpis(prev_start, prev_end)
    kpi_comparisons = {
        "total": _pct_change(total, prev_kpis["total"]),
        "done_count": _pct_change(done_count, prev_kpis["done_count"]),
        "mttr_minutes": _pct_change(mttr_minutes or 0, prev_kpis["mttr_minutes"] or 0, lower_is_better=True),
        "total_downtime": _pct_change(total_downtime, prev_kpis["total_downtime"], lower_is_better=True),
        "missing_root_cause": _pct_change(missing_root_cause, prev_kpis["missing_root_cause"], lower_is_better=True),
    }

    summary_text = _report_summary_text(
        label_period, selected_branch, total, done_count, mttr_minutes, missing_root_cause
    )

    # Top root causes — GROUP BY in SQL
    top_causes = _period_filter(
        db.query(Ticket.root_cause, func.count(Ticket.id).label("cnt"))
    ).filter(
        Ticket.root_cause.isnot(None),
        Ticket.root_cause != "",
    ).group_by(Ticket.root_cause).order_by(func.count(Ticket.id).desc()).limit(10).all()

    # By category
    cat_rows = _period_filter(
        db.query(Ticket.category, func.count(Ticket.id))
    ).group_by(Ticket.category).all()
    cat_labels = _TICKET_CATEGORY_LABELS
    by_category: dict[str, int] = {v: 0 for v in cat_labels.values()}
    for cat, cnt in cat_rows:
        label = cat_labels.get(cat, "อื่น ๆ")
        by_category[label] = by_category.get(label, 0) + int(cnt)

    # By result (done only) -- built generically from live TicketResultOption
    # rows (admin-managed, see CLAUDE.md's ticket-result redesign) instead of
    # 4 hardcoded named buckets, so a newly-added custom option shows up here
    # automatically with no further code changes. A small fixed color map
    # keeps the 3 original built-ins' exact badge colors; anything else
    # (a new custom option, or a truly orphaned legacy value like the old
    # "breakdown") falls back to a plain grey badge.
    result_rows = _period_filter(
        db.query(Ticket.result, func.count(Ticket.id))
    ).filter(Ticket.status == TicketStatus.DONE).group_by(Ticket.result).all()
    result_counts = {r: int(n) for r, n in result_rows}
    no_result_count = result_counts.pop(None, 0)
    result_labels = _ticket_result_labels(db)
    _RESULT_BADGE_CLASS = {
        TicketResult.DONE: "text-bg-success",
        "resolved": "text-bg-success",
        TicketResult.WAITING_PARTS: "text-bg-warning text-dark",
        TicketResult.DUPLICATE: "text-bg-secondary",
        "breakdown": "text-bg-danger",
    }
    result_breakdown = [
        {"label": result_labels.get(value, value), "count": count,
         "badge_class": _RESULT_BADGE_CLASS.get(value, "text-bg-secondary")}
        for value, count in sorted(result_counts.items(), key=lambda kv: -kv[1])
        if count
    ]

    # tickets_in_period already computed by _report_tickets_query() above.
    return templates.TemplateResponse("report_tickets.html", ctx(request, db,
        month=month, year=year,
        now_year=today.year,
        date_from=date_from or "",
        date_to=date_to or "",
        label_period=label_period,
        months_th=months_th,
        all_branches=all_branches,
        selected_branch=selected_branch,
        total=total,
        done_count=done_count,
        open_count=total - done_count,
        mttr_minutes=mttr_minutes,
        total_downtime=int(total_downtime),
        missing_root_cause=missing_root_cause,
        summary_text=summary_text,
        kpi_comparisons=kpi_comparisons,
        top_causes=top_causes,
        by_category=by_category,
        result_breakdown=result_breakdown,
        no_result_count=no_result_count,
        TICKET_RESULT_LABELS=result_labels,
        tickets=tickets_in_period,
    ))


_REPORT_TICKETS_EXPORT_HEADERS = [
    "ลำดับ", "เลขที่ใบแจ้งซ่อม", "วันที่แจ้ง", "วันที่ปิดงาน", "ผู้แจ้ง", "แผนก", "สาขา",
    "อุปกรณ์ (ในระบบ)", "หมวดหมู่", "ความสำคัญ", "วันครบกำหนด", "รายละเอียดปัญหา",
    "สถานะ", "ผู้รับผิดชอบ", "ผลการดำเนินการ", "สาเหตุที่แท้จริง", "การป้องกัน",
    "อะไหล่ที่ใช้", "เวลาหยุดทำงาน (นาที)", "ผู้ตรวจสอบ",
]


@router.get("/reports/tickets/export.xlsx")
def report_tickets_export(
    db: Session = Depends(get_db),
    date_from: str | None = None, date_to: str | None = None,
    month: int | None = None, year: int | None = None,
    branch: str | None = None,
):
    """Tabular counterpart to /reports/tickets' PDF export (a browser
    window.print() of the on-screen page) -- a real .xlsx so the report
    can be filtered/sorted/searched with Excel's own tools instead of
    read off a printed/image snapshot. Honors the exact same period +
    branch filter as whatever's currently showing on the report page
    (via the shared `_report_tickets_query()`), so "export" always means
    "export what I'm looking at right now"."""
    today = date.today()
    qr = _report_tickets_query(db, date_from, date_to, month, year, branch, today)
    result_labels = _ticket_result_labels(db)
    # No admin-managed label table for the 3-state status (same "no
    # shared constant, duplicated at every call site" precedent as
    # web.py's ctx()/assignment.py/telegram_bot.py -- see CLAUDE.md
    # "Things to NOT do" on TicketStatus.WORKING's display label).
    status_labels = {"stalled": "งานค้าง", "working": "กำลังดำเนินการ", "done": "เสร็จแล้ว"}

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Tickets"
    ws.append(_REPORT_TICKETS_EXPORT_HEADERS)
    for i, t in enumerate(qr["tickets"], start=1):
        asset_label = (t.asset.device_code or t.asset.pc_name or "") if t.asset else ""
        assignee_label = (t.assignee.full_name or t.assignee.username) if t.assignee else ""
        # Live-resolved (org-wide default, or this ticket's own override)
        # -- Ticket.verified_by itself is never auto-stamped anymore, only
        # written when a Manager explicitly overrides, so reading it raw
        # here would show blank for the common case. `db.get()` hits the
        # session's identity map on repeat calls for the same default
        # user id, so this doesn't add a real per-row query cost.
        _verifier = _resolve_ticket_verifier(db, t)
        verified_by_label = (_verifier.full_name or _verifier.username) if _verifier else ""
        ws.append([_xlsx_safe(v) for v in [
            i, t.code,
            t.created_at.strftime("%Y-%m-%d %H:%M") if t.created_at else "",
            t.resolved_at.strftime("%Y-%m-%d %H:%M") if t.resolved_at else "",
            t.reporter_name or "", t.department or "", t.branch or "",
            asset_label,
            _TICKET_CATEGORY_LABELS.get(t.category, t.category or ""),
            Priority.LABELS.get(t.priority, t.priority or ""),
            _fmt_date(t.due_date),
            t.description or t.title or "",
            status_labels.get(t.status, t.status or ""),
            assignee_label,
            result_labels.get(t.result, t.result or ""),
            t.root_cause or "", t.preventive_action or "", t.spare_parts or "",
            t.downtime_minutes if t.downtime_minutes is not None else "",
            verified_by_label,
        ]])
    widths = [6, 16, 16, 16, 20, 14, 12, 16, 18, 10, 12, 40,
              14, 18, 16, 30, 30, 20, 14, 20]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
    ws.freeze_panes = "A2"
    # Turn-key filter dropdowns on every header column -- the whole point
    # of this export (vs. the printed/PDF report) is letting the org
    # filter/search with Excel's own tools without an extra manual step.
    ws.auto_filter.ref = ws.dimensions

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    filename = f"repair-tickets-{today:%Y%m%d-%H%M%S}.xlsx"
    return Response(
        content=buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/reports/consumables", response_class=HTMLResponse)
def report_consumables(
    request: Request, db: Session = Depends(get_db),
    date_from: str | None = None, date_to: str | None = None,
    month: int | None = None, year: int | None = None,
    department: str | None = None,
    consumable_id: int | None = None,
    page: int = 1,
):
    today = date.today()
    months_th = ["", "มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม",
                 "มิถุนายน", "กรกฎาคม", "สิงหาคม", "กันยายน", "ตุลาคม",
                 "พฤศจิกายน", "ธันวาคม"]
    period_start, period_end, label_period, month, year = _report_period(
        date_from, date_to, month, year, today
    )

    departments_used = sorted({
        d for (d,) in db.query(ConsumableIssue.department)
                        .filter(ConsumableIssue.department.isnot(None),
                                ConsumableIssue.department != "")
                        .distinct()
    })
    selected_department = department if department in departments_used else ""
    all_consumables = db.query(Consumable).order_by(Consumable.category, Consumable.name).all()

    def _period_filter(q):
        q = q.filter(ConsumableIssue.issued_at >= period_start,
                     ConsumableIssue.issued_at < period_end)
        if selected_department:
            q = q.filter(ConsumableIssue.department == selected_department)
        if consumable_id:
            q = q.filter(ConsumableIssue.consumable_id == consumable_id)
        return q

    # ── SQL aggregations ──────────────────────────────────────────────────
    total_qty = _period_filter(
        db.query(func.coalesce(func.sum(ConsumableIssue.qty), 0))
    ).scalar() or 0
    total_issues = _period_filter(db.query(func.count(ConsumableIssue.id))).scalar() or 0
    distinct_receivers = _period_filter(
        db.query(func.count(func.distinct(ConsumableIssue.issued_to)))
    ).scalar() or 0

    by_item = (
        _period_filter(
            db.query(Consumable.name, func.sum(ConsumableIssue.qty))
              .join(ConsumableIssue, ConsumableIssue.consumable_id == Consumable.id)
        )
        .group_by(Consumable.name)
        .order_by(func.sum(ConsumableIssue.qty).desc())
        .limit(10).all()
    )
    by_person = (
        _period_filter(db.query(ConsumableIssue.issued_to, func.sum(ConsumableIssue.qty)))
        .group_by(ConsumableIssue.issued_to)
        .order_by(func.sum(ConsumableIssue.qty).desc())
        .limit(10).all()
    )

    # ── Detail table (paginated raw log) ───────────────────────────────────
    detail_query = _period_filter(db.query(ConsumableIssue)).order_by(ConsumableIssue.issued_at.desc())
    issues, pagination = paginate(detail_query, page=page, per_page=50)

    filters = {
        "date_from": date_from, "date_to": date_to,
        "month": month, "year": year,
        "department": selected_department, "consumable_id": consumable_id,
    }

    return templates.TemplateResponse("report_consumables.html", ctx(request, db,
        month=month, year=year,
        now_year=today.year,
        date_from=date_from or "",
        date_to=date_to or "",
        label_period=label_period,
        months_th=months_th,
        departments_used=departments_used,
        selected_department=selected_department,
        all_consumables=all_consumables,
        selected_consumable_id=consumable_id,
        total_qty=int(total_qty),
        total_issues=total_issues,
        distinct_receivers=distinct_receivers,
        by_item=by_item,
        by_person=by_person,
        issues=issues,
        pagination=pagination,
        page_query=build_query_string(filters),
    ))


# --- data purge (supervisor only) ------------------------------------------
def _purge_cutoff(scope: str, before_date: str | None) -> tuple[datetime | None, bool]:
    """Returns (cutoff, valid). scope == 'all' is always valid with cutoff
    None (no date restriction). scope == 'before' needs a parseable date --
    an empty/invalid one is (None, False) so the caller can reject it,
    distinct from the deliberate "no date filter at all" case.
    """
    if scope == "before":
        if not before_date:
            return None, False
        try:
            d = date.fromisoformat(before_date)
            return datetime(d.year, d.month, d.day), True
        except ValueError:
            return None, False
    return None, True


def _selective_purge_plan(db: Session, cutoff: datetime | None, types: list[str], ticket_cats: list[str]) -> dict:
    """Work out exactly which rows a selective purge would delete, honoring
    cross-references the same way the single-row delete routes already do:
    an asset still tied to a ticket/consumable-issue that will survive this
    same operation is skipped (asset_delete()'s guard, applied in bulk), and
    an employee who still owns a surviving asset is skipped (employees_delete()'s
    guard). Because tickets/consumables are resolved first, an asset whose
    only blocker is itself being purged in this same request becomes
    deletable -- and likewise for an employee whose only asset is purged
    alongside them.
    """
    plan = {
        "ticket_ids": [], "consumable_ids": [], "asset_ids": [], "employee_ids": [],
        "asset_skip": 0, "employee_skip": 0, "ticket_oldest": None,
    }

    if "tickets" in types:
        f = [Ticket.status == TicketStatus.DONE]
        if cutoff is not None:
            f.append(Ticket.created_at < cutoff)
        if ticket_cats:
            f.append(Ticket.category.in_(ticket_cats))
        plan["ticket_ids"] = [r[0] for r in db.query(Ticket.id).filter(*f).all()]
        plan["ticket_oldest"] = db.query(func.min(Ticket.created_at)).filter(*f).scalar()

    if "consumables" in types:
        f = [Consumable.created_at < cutoff] if cutoff is not None else []
        plan["consumable_ids"] = [r[0] for r in db.query(Consumable.id).filter(*f).all()]

    if "assets" in types:
        surviving_ticket_asset_ids = {
            r[0] for r in db.query(Ticket.asset_id)
            .filter(Ticket.asset_id.isnot(None), ~Ticket.id.in_(plan["ticket_ids"] or [-1]))
            .all()
        }
        surviving_issue_asset_ids = {
            r[0] for r in db.query(ConsumableIssue.asset_id)
            .filter(ConsumableIssue.asset_id.isnot(None),
                    ~ConsumableIssue.consumable_id.in_(plan["consumable_ids"] or [-1]))
            .all()
        }
        blocked_asset_ids = surviving_ticket_asset_ids | surviving_issue_asset_ids
        f = [Asset.created_at < cutoff] if cutoff is not None else []
        candidate_ids = [r[0] for r in db.query(Asset.id).filter(*f).all()]
        plan["asset_ids"] = [i for i in candidate_ids if i not in blocked_asset_ids]
        plan["asset_skip"] = len(candidate_ids) - len(plan["asset_ids"])

    if "employees" in types:
        surviving_owner_ids = {
            r[0] for r in db.query(Asset.employee_id)
            .filter(Asset.employee_id.isnot(None), ~Asset.id.in_(plan["asset_ids"] or [-1]))
            .all()
        }
        f = [Employee.created_at < cutoff] if cutoff is not None else []
        candidate_ids = [r[0] for r in db.query(Employee.id).filter(*f).all()]
        plan["employee_ids"] = [i for i in candidate_ids if i not in surviving_owner_ids]
        plan["employee_skip"] = len(candidate_ids) - len(plan["employee_ids"])

    return plan


def _selective_purge_preview(db: Session, cutoff: datetime | None, types: list[str], ticket_cats: list[str]) -> dict:
    plan = _selective_purge_plan(db, cutoff, types, ticket_cats)
    event_count = 0
    if plan["ticket_ids"]:
        event_count = db.query(func.count(TicketEvent.id)).filter(
            TicketEvent.ticket_id.in_(plan["ticket_ids"])
        ).scalar() or 0
    return {
        "ticket_count": len(plan["ticket_ids"]),
        "event_count": event_count,
        "ticket_oldest": plan["ticket_oldest"],
        "consumable_count": len(plan["consumable_ids"]),
        "asset_count": len(plan["asset_ids"]),
        "asset_skip_count": plan["asset_skip"],
        "employee_count": len(plan["employee_ids"]),
        "employee_skip_count": plan["employee_skip"],
        "total": (len(plan["ticket_ids"]) + len(plan["consumable_ids"])
                  + len(plan["asset_ids"]) + len(plan["employee_ids"])),
    }


# --- Print Template Designer (tab=print_template, any admin) ----------------
# Lets an org upload its own real paper form (PDF/Excel/image) and mark
# which region is which ticket/asset/employee field, so the printed
# repair ticket can look like that org's own form instead of the one
# hardcoded F-IT-01 layout in ticket_print.html. See CLAUDE.md "Print
# template designer". Deliberately NOT supervisor-gated (unlike AI Mode /
# Backup & Restore right after it) -- every admin can manage this.
_PT_FLASH = "/settings?tab=print_template"
_PT_MAX_BYTES = 15 * 1024 * 1024  # 15MB -- covers a scanned multi-page PDF


def _pt_paper_size_mm(preset: str, orientation: str, custom_w: str, custom_h: str) -> tuple[int, int]:
    if preset == "custom":
        try:
            w, h = int(custom_w), int(custom_h)
        except (TypeError, ValueError):
            w, h = 210, 297
    elif preset in print_templates.PAPER_SIZE_PRESETS:
        _label, w, h = print_templates.PAPER_SIZE_PRESETS[preset]
    else:
        w, h = 210, 297
    if orientation == "landscape":
        w, h = h, w
    return w, h


@router.post("/settings/print-templates/upload")
async def print_template_upload(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    upload = form.get("file")
    name = (form.get("name") or "").strip()
    paper_preset = form.get("paper_preset") or "a4"
    orientation = form.get("orientation") or "portrait"
    match_original = form.get("match_original") == "on"
    custom_w = form.get("custom_width_mm") or ""
    custom_h = form.get("custom_height_mm") or ""

    if not upload or not hasattr(upload, "file"):
        return flash(_PT_FLASH, "ไม่ได้แนบไฟล์", "danger")
    if not name:
        return flash(_PT_FLASH, "กรุณาระบุชื่อ template", "danger")
    data = await upload.read()
    if len(data) > _PT_MAX_BYTES:
        return flash(_PT_FLASH, "ไฟล์ใหญ่เกินไป (จำกัดไม่เกิน 15MB)", "danger")
    content_type = (getattr(upload, "content_type", "") or "")
    filename = getattr(upload, "filename", "") or ""
    source_type = print_templates.detect_source_type(filename, content_type)
    if not source_type:
        return flash(_PT_FLASH, "รองรับเฉพาะไฟล์ .pdf .xlsx .png .jpg .webp เท่านั้น", "danger")

    page_count = 1
    try:
        if source_type == PrintTemplateSourceType.PDF:
            page_count = print_templates.pdf_page_count(data)
            width_mm, height_mm = (
                print_templates.pdf_page_size_mm(data, 1) if match_original
                else _pt_paper_size_mm(paper_preset, orientation, custom_w, custom_h)
            )
        elif source_type == PrintTemplateSourceType.EXCEL:
            width_mm, height_mm = (
                print_templates.excel_page_size_mm(data) if match_original
                else _pt_paper_size_mm(paper_preset, orientation, custom_w, custom_h)
            )
        else:  # image -- no trustworthy physical size in the file itself
            width_mm, height_mm = _pt_paper_size_mm(paper_preset, orientation, custom_w, custom_h)
    except Exception:
        return flash(_PT_FLASH, "ไม่สามารถอ่านไฟล์นี้ได้ ตรวจสอบว่าไฟล์ไม่เสียหาย", "danger")

    tpl = PrintTemplate(
        name=name, source_type=source_type, source_file=data,
        source_mime=content_type, source_filename=filename,
        page_width_mm=width_mm, page_height_mm=height_mm, page_count=page_count,
        created_by=request.session.get("user", ""),
    )
    db.add(tpl)
    db.commit()
    return RedirectResponse(f"/settings/print-templates/{tpl.id}/edit", status_code=303)


@router.post("/settings/print-templates/{template_id}/activate")
def print_template_activate(template_id: int, db: Session = Depends(get_db)):
    tpl = db.get(PrintTemplate, template_id)
    if not tpl:
        return flash(_PT_FLASH, "ไม่พบ template", "danger")
    db.query(PrintTemplate).update({PrintTemplate.is_active: False})
    tpl.is_active = True
    db.commit()
    return flash(_PT_FLASH, f'ตั้ง "{tpl.name}" เป็น template ที่ใช้งานแล้ว')


@router.post("/settings/print-templates/{template_id}/deactivate")
def print_template_deactivate(template_id: int, db: Session = Depends(get_db)):
    tpl = db.get(PrintTemplate, template_id)
    if tpl:
        tpl.is_active = False
        db.commit()
    return flash(_PT_FLASH, "ปิดใช้งาน template แล้ว (กลับไปใช้แบบฟอร์มเดิม)")


@router.post("/settings/print-templates/{template_id}/delete")
def print_template_delete(template_id: int, db: Session = Depends(get_db)):
    tpl = db.get(PrintTemplate, template_id)
    if tpl:
        db.delete(tpl)
        db.commit()
    return flash(_PT_FLASH, "ลบ template แล้ว")


@router.get("/settings/print-templates/{template_id}/edit", response_class=HTMLResponse)
def print_template_edit(template_id: int, request: Request, db: Session = Depends(get_db), page: int = 1):
    tpl = db.get(PrintTemplate, template_id)
    if not tpl:
        return flash(_PT_FLASH, "ไม่พบ template", "danger")
    grid = None
    sheet_names = []
    col_letters = []
    preview_ticket = None
    resolved_by_id = {}
    current_page = max(1, min(page, tpl.page_count))
    if tpl.source_type == PrintTemplateSourceType.EXCEL:
        sheet_names = print_templates.excel_sheet_names(tpl.source_file)
        sheet_name = request.query_params.get("sheet") or sheet_names[0]
        grid = print_templates.excel_sheet_grid(tpl.source_file, sheet_name)
        col_letters = [get_column_letter(i) for i in range(1, grid["n_cols"] + 1)]
    else:
        # Coordinate mode only -- render each marked field's real value from
        # the most recent ticket right inside its box, so repositioning it
        # here shows exactly what will print (same resolver the print-time
        # renderer/preview use, via resolve_fields()) instead of a bare
        # colored box + field-name label.
        preview_ticket = _pt_pick_preview_ticket(db, None)
        if preview_ticket:
            verifier = _resolve_ticket_verifier(db, preview_ticket)
            resolved = print_templates.resolve_fields(db, tpl.fields, preview_ticket, verifier)
            resolved_by_id = {r["id"]: r for r in resolved}
    return templates.TemplateResponse(
        "print_template_editor.html",
        ctx(request, db, template=tpl, grid=grid, sheet_names=sheet_names, current_page=current_page,
            col_letters=col_letters, preview_ticket=preview_ticket, resolved_by_id=resolved_by_id,
            FIELD_CATALOG=print_templates.FIELD_CATALOG,
            MARK_FIELD_VALUE_SOURCES={k: v(db) for k, v in print_templates.MARK_FIELD_VALUE_SOURCES.items()},
            field_label=print_templates.field_label,
            field_kind=print_templates.field_kind),
    )


@router.get("/settings/print-templates/{template_id}/background")
def print_template_background(template_id: int, page: int = 1, db: Session = Depends(get_db)):
    """Serves the background image the coordinate-mode editor (and the
    print-time renderer) draws fields on top of -- the raw upload for an
    image source, a rasterized page for a PDF source. Not used for Excel."""
    tpl = db.get(PrintTemplate, template_id)
    if not tpl:
        return Response(status_code=404)
    if tpl.source_type == PrintTemplateSourceType.PDF:
        png = print_templates.render_pdf_page_png(tpl.source_file, page)
        return Response(content=png, media_type="image/png")
    if tpl.source_type == PrintTemplateSourceType.IMAGE:
        return Response(content=tpl.source_file, media_type=tpl.source_mime or "image/png")
    return Response(status_code=404)


@router.post("/settings/print-templates/{template_id}/fields")
async def print_template_field_add(template_id: int, request: Request, db: Session = Depends(get_db)):
    tpl = db.get(PrintTemplate, template_id)
    if not tpl:
        return flash(_PT_FLASH, "ไม่พบ template", "danger")
    form = await request.form()
    field_key = form.get("field_key") or ""
    valid_keys = {k for _label, fields in print_templates.FIELD_CATALOG.values() for k in fields}
    if field_key not in valid_keys:
        return flash(f"/settings/print-templates/{template_id}/edit", "ไม่รู้จัก field นี้", "danger")

    row = PrintTemplateField(
        template_id=template_id, field_key=field_key,
        expected_value=form.get("expected_value") or None,
        custom_label=(form.get("custom_label") or None) if field_key == "custom_static" else None,
        custom_text=(form.get("custom_text") or None) if field_key == "custom_static" else None,
        erase_background=form.get("erase_background") == "on",
        font_size_pt=int(form.get("font_size_pt") or 10),
        align=form.get("align") or "left",
    )
    if tpl.source_type == PrintTemplateSourceType.EXCEL:
        row.sheet_name = form.get("sheet_name") or None
        row.cell_ref = (form.get("cell_ref") or "").strip().upper() or None
    else:
        row.page_number = int(form.get("page_number") or 1)
        row.x_pct = int(float(form.get("x_pct") or 0) * 10)
        row.y_pct = int(float(form.get("y_pct") or 0) * 10)
        row.width_pct = int(float(form.get("width_pct") or 0) * 10)
        row.height_pct = int(float(form.get("height_pct") or 0) * 10)
    db.add(row)
    db.commit()
    return RedirectResponse(f"/settings/print-templates/{template_id}/edit", status_code=303)


@router.post("/settings/print-templates/{template_id}/fields/{field_id}/delete")
def print_template_field_delete(template_id: int, field_id: int, db: Session = Depends(get_db)):
    row = db.get(PrintTemplateField, field_id)
    if row and row.template_id == template_id:
        db.delete(row)
        db.commit()
    return RedirectResponse(f"/settings/print-templates/{template_id}/edit", status_code=303)


@router.post("/settings/print-templates/{template_id}/fields/{field_id}/reposition")
async def print_template_field_reposition(template_id: int, field_id: int, request: Request,
                                            db: Session = Depends(get_db)):
    """Called via fetch() from the editor's drag/resize handles on an
    already-placed marker -- a small JSON endpoint (not a redirect) so
    dragging doesn't reload the page mid-gesture. Coordinate-mode fields
    only (Excel cell-mode fields have no x/y_pct to move)."""
    row = db.get(PrintTemplateField, field_id)
    if not row or row.template_id != template_id:
        return {"ok": False, "error": "ไม่พบ field นี้"}
    form = await request.form()
    try:
        row.x_pct = int(float(form.get("x_pct")) * 10)
        row.y_pct = int(float(form.get("y_pct")) * 10)
        row.width_pct = int(float(form.get("width_pct")) * 10)
        row.height_pct = int(float(form.get("height_pct")) * 10)
    except (TypeError, ValueError):
        return {"ok": False, "error": "ค่าตำแหน่งไม่ถูกต้อง"}
    db.commit()
    return {"ok": True}


def _pt_pick_preview_ticket(db: Session, ticket_id: int | None) -> Ticket | None:
    if ticket_id:
        t = db.get(Ticket, ticket_id)
        if t:
            return t
    return db.query(Ticket).order_by(Ticket.id.desc()).first()


@router.get("/settings/print-templates/{template_id}/preview", response_class=HTMLResponse)
def print_template_preview(template_id: int, request: Request, db: Session = Depends(get_db),
                            ticket_id: int | None = None):
    tpl = db.get(PrintTemplate, template_id)
    if not tpl:
        return flash(_PT_FLASH, "ไม่พบ template", "danger")
    ticket = _pt_pick_preview_ticket(db, ticket_id)
    if not ticket:
        return flash(_PT_FLASH, "ยังไม่มีใบงานในระบบให้พรีวิว", "danger")
    return _render_print_template(request, db, tpl, ticket, is_preview=True)


def _render_print_template(request: Request, db: Session, tpl: PrintTemplate, ticket: Ticket,
                            is_preview: bool = False):
    if tpl.source_type == PrintTemplateSourceType.EXCEL:
        verifier = _resolve_ticket_verifier(db, ticket)
        filled = print_templates.fill_excel_template(db, tpl.source_file, tpl.fields, ticket, verifier)
        fname = f"{ticket.code}.xlsx"
        return Response(
            content=filled,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )
    verifier = _resolve_ticket_verifier(db, ticket)
    resolved = print_templates.resolve_fields(db, tpl.fields, ticket, verifier)
    pages = list(range(1, (tpl.page_count if tpl.source_type == PrintTemplateSourceType.PDF else 1) + 1))
    return templates.TemplateResponse(
        "print_template_render.html",
        ctx(request, db, template=tpl, ticket=ticket, resolved_fields=resolved, pages=pages,
            is_preview=is_preview),
    )


# --- AI Mode (tab=ai, supervisor only) --------------------------------------
# Prototype feature: embed resolved tickets + imported legacy cases so
# ticket_new.html can surface "similar cases solved before". Provider is
# restricted to Gemini/OpenAI (the only two with an embedding API) — see
# CLAUDE.md "AI Mode knowledge base" for the full design rationale.
_AI_FLASH = "/settings?tab=ai"

# Score bands for the "% marked helpful" feedback breakdown on Settings →
# AI Mode -- deliberately the same bands named in CLAUDE.md's feedback-loop
# plan (55-70 / 70-85 / 85+). `TicketKnowledgeFeedback.similarity_score` is
# stored on the same 0-100 scale the panel actually displays ("ใกล้เคียง
# 62.3%"), not the raw 0-1 cosine value -- so 55 here lines up with the
# most lenient of `knowledge._MIN_SIMILARITY_BY_TIER`'s floors (tier
# "device", 0.55) times 100 -- the "category"/"all" tiers now demand a
# stricter 0.70/0.75 (see that dict's own docstring for why).
_AI_FEEDBACK_BANDS = (("55–70%", 55.0, 70.0), ("70–85%", 70.0, 85.0), ("85–100%", 85.0, 100.0001))


def _ai_feedback_band_stats(db: Session) -> list[dict]:
    """One row per score band: how many 👍/👎 have landed in it and what
    fraction were marked helpful. Read manually by a supervisor to decide
    whether `knowledge._MIN_SIMILARITY` needs adjusting -- see
    TicketKnowledgeFeedback's own docstring for why this is deliberately
    not wired into any automatic threshold tuning."""
    out = []
    for label, lo, hi in _AI_FEEDBACK_BANDS:
        total, helpful = db.query(
            func.count(TicketKnowledgeFeedback.id),
            func.sum(case((TicketKnowledgeFeedback.helpful == True, 1), else_=0)),  # noqa: E712
        ).filter(
            TicketKnowledgeFeedback.similarity_score >= lo,
            TicketKnowledgeFeedback.similarity_score < hi,
        ).one()
        total = total or 0
        helpful = helpful or 0
        out.append({
            "label": label, "total": total, "helpful": helpful,
            "pct": round(helpful / total * 100, 1) if total else None,
        })
    return out


@router.post("/settings/ai/save")
async def settings_ai_save(request: Request, db: Session = Depends(get_db)):
    """Backs 3 independent forms on the AI Mode tab (the enable strip, the
    Gemini card, the OpenAI card) that all POST here separately — each
    submits only its own fields, so this reads the raw form dict and only
    touches a runtime_config key when its field was actually present,
    rather than typed Form(...) params (which default to "" for a field
    that simply isn't part of THIS particular submission, and would
    silently blank out the other card's stored settings).

    The provider-active checkboxes (`gemini_active`/`openai_active`) are
    always outside their card's `fieldset disabled`, each paired with a
    same-named hidden fallback input so an unchecked toggle still submits
    (checkbox-before-hidden ordering — first value wins) instead of being
    silently absent like a bare checkbox would be.
    """
    require_supervisor(request, db)
    form = await request.form()
    cur = runtime_config.ai_config(db)

    if "gemini_key" in form:
        new_key = _sensitive(form.get("gemini_key", "").strip(), bool(cur["gemini"]["key"]))
        if new_key is not None:
            runtime_config.set_value(db, runtime_config.KEY_AI_GEMINI_KEY, new_key)
    if "gemini_embed_model" in form:
        runtime_config.set_value(db, runtime_config.KEY_AI_GEMINI_EMBED_MODEL,
                                 form.get("gemini_embed_model", "").strip())
    if "gemini_chat_model" in form:
        runtime_config.set_value(db, runtime_config.KEY_AI_GEMINI_CHAT_MODEL,
                                 form.get("gemini_chat_model", "").strip())

    if "openai_key" in form:
        new_key = _sensitive(form.get("openai_key", "").strip(), bool(cur["openai"]["key"]))
        if new_key is not None:
            runtime_config.set_value(db, runtime_config.KEY_AI_OPENAI_KEY, new_key)
    if "openai_embed_model" in form:
        runtime_config.set_value(db, runtime_config.KEY_AI_OPENAI_EMBED_MODEL,
                                 form.get("openai_embed_model", "").strip())
    if "openai_chat_model" in form:
        runtime_config.set_value(db, runtime_config.KEY_AI_OPENAI_CHAT_MODEL,
                                 form.get("openai_chat_model", "").strip())

    # Active provider: a toggle turning ON always wins outright (the other
    # provider is implicitly no longer active, since ai_provider is a
    # single value) -- a toggle turning OFF only clears ai_provider if it
    # was the one currently active, so submitting the other card's form
    # (which never includes this field at all) can't accidentally clear it.
    if "gemini_active" in form:
        if form.get("gemini_active") == "1":
            runtime_config.set_value(db, runtime_config.KEY_AI_PROVIDER, "gemini")
        elif cur["provider"] == "gemini":
            runtime_config.set_value(db, runtime_config.KEY_AI_PROVIDER, "")
    if "openai_active" in form:
        if form.get("openai_active") == "1":
            runtime_config.set_value(db, runtime_config.KEY_AI_PROVIDER, "openai")
        elif cur["provider"] == "openai":
            runtime_config.set_value(db, runtime_config.KEY_AI_PROVIDER, "")
    db.commit()

    # Enable is only ever allowed to stick if the active provider is
    # actually usable — a free-text model-id field has no other safety
    # net, so this check is what stops "enabled" from silently meaning
    # "half-configured" the moment someone opens ticket_new.html.
    if "ai_enabled" in form:
        enabled_requested = form.get("ai_enabled") == "1"
        if enabled_requested and not runtime_config.ai_dialect_supported(db):
            runtime_config.set_value(db, runtime_config.KEY_AI_ENABLED, "false")
            db.commit()
            return flash(
                _AI_FLASH,
                "เปิดใช้งาน AI Mode ไม่ได้ — ฟีเจอร์นี้รองรับเฉพาะฐานข้อมูล PostgreSQL เท่านั้น",
                "warning",
            )
        if enabled_requested:
            refreshed = runtime_config.ai_config(db)
            provider = refreshed["provider"]
            provider_cfg = refreshed.get(provider) if provider else None
            ready = bool(provider_cfg and provider_cfg["key"]
                         and provider_cfg["embed_model"] and provider_cfg["chat_model"])
            if not ready:
                runtime_config.set_value(db, runtime_config.KEY_AI_ENABLED, "false")
                db.commit()
                return flash(
                    _AI_FLASH,
                    "บันทึกค่าตั้งต้นแล้ว แต่เปิดใช้งาน AI Mode ไม่ได้ — "
                    "ต้องเลือกผู้ให้บริการ 1 ตัว และกรอก API key + ชื่อโมเดลทั้งสองช่องให้ครบก่อน",
                    "warning",
                )
        runtime_config.set_value(db, runtime_config.KEY_AI_ENABLED, "true" if enabled_requested else "false")
        db.commit()
    return flash(_AI_FLASH, "บันทึกการตั้งค่า AI Mode แล้ว", "success")


@router.post("/settings/ai/test-provider")
def settings_ai_test_provider(
    request: Request,
    db: Session = Depends(get_db),
    provider: str = Form(...),
):
    """Validate the saved API key for `provider` by listing its models, and
    return the usable embedding/chat model ids as JSON so the AI tab can
    offer them as pick-lists (prevents mistyped model names). Also flags a
    saved model id that isn't in the provider's list. Returns JSON (the AI
    tab calls this with fetch), not a flash redirect. Uses the saved key —
    save the key first, then test."""
    require_supervisor(request, db)
    if provider not in ("gemini", "openai"):
        return {"ok": False, "error": "ผู้ให้บริการไม่ถูกต้อง"}
    cur = runtime_config.ai_config(db)[provider]
    if not cur["key"]:
        return {"ok": False, "error": "กรุณากรอก API key แล้วกดบันทึกก่อนจึงจะทดสอบได้"}
    try:
        models = ai_providers.list_models(provider, cur["key"], timeout=10.0)
    except ai_providers.AiProviderError as e:
        return {"ok": False, "error": str(e)}

    embed_list, chat_list = models["embed"], models["chat"]
    notes = [f"เชื่อมต่อสำเร็จ · พบโมเดล embedding {len(embed_list)} รุ่น, chat {len(chat_list)} รุ่น"]
    if cur["embed_model"] and cur["embed_model"] not in embed_list:
        notes.append(f"⚠ โมเดล embedding ที่ตั้งไว้ ‘{cur['embed_model']}’ ไม่อยู่ในรายการ")
    if cur["chat_model"] and cur["chat_model"] not in chat_list:
        notes.append(f"⚠ โมเดล chat ที่ตั้งไว้ ‘{cur['chat_model']}’ ไม่อยู่ในรายการ")
    return {"ok": True, "message": " · ".join(notes), "embed": embed_list, "chat": chat_list}


@router.post("/settings/ai/reindex")
def settings_ai_reindex(request: Request, db: Session = Depends(get_db)):
    require_supervisor(request, db)
    try:
        result = knowledge.reindex_all(db)
    except ai_providers.AiProviderError as e:
        return flash(_AI_FLASH, f"สร้าง embedding ใหม่ไม่สำเร็จ: {e}", "danger")
    return flash(_AI_FLASH, f"สร้าง embedding ใหม่แล้ว {result['count']} รายการ", "success")


_AI_IMPORT_ROW_CAP = 2000


@router.post("/settings/ai/import/upload")
async def settings_ai_import_upload(request: Request, db: Session = Depends(get_db)):
    require_supervisor(request, db)
    provider_cfg = runtime_config.ai_active_provider_config(db)
    if not provider_cfg:
        return flash(_AI_FLASH, "กรุณาตั้งค่าและเปิดใช้งาน AI Mode ก่อน", "danger")
    if not provider_cfg.get("chat_model"):
        return flash(_AI_FLASH, "กรุณากรอกชื่อโมเดลอ่านข้อมูล (chat model) ก่อน — ใช้เดาคอลัมน์จากไฟล์ Excel", "danger")

    form = await request.form()
    upload = form.get("file")
    if not upload or not hasattr(upload, "file"):
        return flash(_AI_FLASH, "ไม่ได้แนบไฟล์", "danger")
    try:
        wb = openpyxl.load_workbook(upload.file, read_only=True, data_only=True)
    except Exception as e:
        return flash(_AI_FLASH, f"อ่านไฟล์ไม่ได้: {e}", "danger")
    ws = wb.active
    all_rows = list(ws.iter_rows(values_only=True))
    if not all_rows:
        return flash(_AI_FLASH, "ไฟล์ว่างเปล่า", "danger")

    headers = [str(h).strip() if h is not None else "" for h in all_rows[0]]
    data_rows = [list(r) for r in all_rows[1:] if r and any(v not in (None, "") for v in r)]
    if not data_rows:
        return flash(_AI_FLASH, "ไม่พบข้อมูลในไฟล์ (มีแค่แถวหัวคอลัมน์)", "danger")
    if len(data_rows) > _AI_IMPORT_ROW_CAP:
        return flash(
            _AI_FLASH,
            f"ไฟล์มี {len(data_rows)} แถว เกินขีดจำกัด {_AI_IMPORT_ROW_CAP:,} แถวต่อการนำเข้าหนึ่งครั้ง "
            "— กรุณาแบ่งไฟล์แล้วนำเข้าทีละส่วน",
            "danger",
        )

    try:
        mapping_guess = ai_providers.guess_column_mapping(
            provider_cfg["provider"], provider_cfg["key"], provider_cfg["chat_model"],
            headers, data_rows[:5],
        )
    except ai_providers.AiProviderError:
        # AI couldn't guess -- confirm page just starts with every dropdown
        # unselected instead of failing the whole upload.
        mapping_guess = {"problem": None, "solution": None, "category": None,
                          "department": None, "asset_type": None}

    return templates.TemplateResponse(
        "settings_ai_import_preview.html",
        ctx(request, db,
            filename=upload.filename or "import.xlsx",
            headers=headers,
            sample_rows=data_rows[:10],
            row_count=len(data_rows),
            mapping_guess=mapping_guess,
            rows_json=json.dumps(data_rows),
        ),
    )


@router.post("/settings/ai/import/confirm")
def settings_ai_import_confirm(
    request: Request,
    db: Session = Depends(get_db),
    filename: str = Form(""),
    rows_json: str = Form(...),
    problem_col: str = Form(""),
    solution_col: str = Form(""),
    category_col: str = Form(""),
    department_col: str = Form(""),
    asset_type_col: str = Form(""),
):
    me = require_supervisor(request, db)
    try:
        rows = json.loads(rows_json)
    except json.JSONDecodeError:
        return flash(_AI_FLASH, "ข้อมูลที่ส่งมาไม่ถูกต้อง กรุณาอัปโหลดไฟล์ใหม่", "danger")

    def _idx(v):
        return int(v) if v not in ("", None) else None

    mapping = {
        "problem": _idx(problem_col), "solution": _idx(solution_col),
        "category": _idx(category_col), "department": _idx(department_col),
        "asset_type": _idx(asset_type_col),
    }
    try:
        result = knowledge.commit_import(db, filename, me.username, mapping, rows)
    except ai_providers.AiProviderError as e:
        return flash(_AI_FLASH, f"นำเข้าไม่สำเร็จ: {e}", "danger")
    return flash(
        _AI_FLASH,
        f"นำเข้าเสร็จ: เพิ่ม {result['created']} รายการ · ข้าม {result['skipped']}",
        "success" if result["created"] else "warning",
    )


def _format_knowledge_case_date(value) -> str | None:
    """Postgres/MySQL DBAPI drivers hand back a real `datetime` for a raw
    SQL timestamp column; SQLite's driver (dev only) hands back a plain
    ISO-format string instead when the query goes through `text()` rather
    than the ORM. Handle both so this doesn't 500 in local dev."""
    if not value:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    return value.strftime("%d/%m/%Y")


@router.get("/api/ai/similar-tickets")
def api_ai_similar_tickets(q: str = "", ticket_id: int | None = None, db: Session = Depends(get_db)):
    """Backs ticket_detail.html's "แผงเคสที่คล้ายกัน" panel (moved here from
    ticket_new.html 2026-09-02). Always returns an empty list (never an
    error status) when AI Mode is off/unconfigured or the query is too
    short — the panel treats an empty list as "nothing to show", not a
    failure.

    `ticket_id` scopes the search to that ticket's own asset type/category
    first (see `knowledge.search_similar()`'s tiered fallback) -- passed
    by the panel's auto-fetch-on-load search. Omitted entirely by the
    panel's manual search box, which deliberately searches the whole
    corpus instead (an escape hatch for when the auto-scoped suggestions
    aren't what the admin is looking for). It also doubles as the
    self-match exclusion: the ticket being viewed is dropped from its own
    candidate set (real production report -- a resolved ticket's own
    panel was suggesting itself as a "similar case")."""
    if not runtime_config.ai_config(db)["enabled"] or len((q or "").strip()) < 15:
        return {"results": [], "tier": None}
    asset_type = None
    category = None
    if ticket_id:
        t = db.get(Ticket, ticket_id)
        if t:
            asset_type = t.asset.asset_type if t.asset else None
            category = t.category
    found = knowledge.search_similar(db, q, limit=30, asset_type=asset_type, category=category,
                                      exclude_ticket_id=ticket_id)
    return {
        "tier": found["tier"],
        "results": [
            {
                "id": m["id"],
                "source": m["source"],
                "ticket_code": m.get("ticket_code"),
                # Only meaningful for a real ticket -- an Excel-imported
                # legacy case has no real ticket date to show.
                "case_date": (
                    _format_knowledge_case_date(m.get("case_date"))
                    if m["source"] == "ticket" else None
                ),
                "problem": m["problem_text"],
                "solution": m["solution_text"],
                "similarity": round(float(m["similarity"]) * 100, 1),
            }
            for m in found["results"]
        ]
    }


@router.post("/api/ai/similar-tickets/feedback")
async def api_ai_similar_tickets_feedback(request: Request, db: Session = Depends(get_db)):
    """Records a 👍/👎 on one similar-case suggestion shown in
    ticket_detail.html's panel -- see TicketKnowledgeFeedback's own
    docstring. Fire-and-forget from the panel's own JS: a missing/invalid
    field, or an id that doesn't resolve to a real row, just no-ops rather
    than 500ing, since a failed feedback click must never block viewing
    the ticket. Same public-prefix, no-session-required shape as the
    sibling GET /api/ai/similar-tickets this feedback is attached to."""
    form = await request.form()
    try:
        knowledge_id = int(form.get("knowledge_id"))
        viewing_ticket_id = int(form.get("viewing_ticket_id"))
        similarity_score = float(form.get("similarity_score"))
        helpful = form.get("helpful") == "1"
    except (TypeError, ValueError):
        return {"ok": False}
    if not db.get(TicketKnowledge, knowledge_id) or not db.get(Ticket, viewing_ticket_id):
        return {"ok": False}
    db.add(TicketKnowledgeFeedback(
        viewing_ticket_id=viewing_ticket_id,
        knowledge_id=knowledge_id,
        similarity_score=similarity_score,
        helpful=helpful,
        created_by=request.session.get("user") or "",
    ))
    db.commit()
    return {"ok": True}


@router.get("/settings/data-purge", response_class=HTMLResponse)
def data_purge_page(request: Request):
    return RedirectResponse("/settings?tab=purge", status_code=303)


@router.post("/settings/data-purge")
def data_purge_execute(
    request: Request, db: Session = Depends(get_db),
    scope: str = Form("all"),
    before_date: str = Form(""),
    types: list[str] = Form(default=[]),
    categories: list[str] = Form(default=[]),
    password: str = Form(""),
):
    me = require_supervisor(request, db)
    cutoff, valid = _purge_cutoff(scope, before_date or None)

    if not verify_password(password, me.password_hash):
        # The tab's preview normally derives scope/before_date/types from the
        # query string (see _settings_page_ctx) -- but a POST has none, so
        # override with what was actually submitted or the reopened modal
        # would show an empty-selection preview instead of the admin's
        # actual selection.
        page_ctx = _settings_page_ctx(request, db, "purge")
        page_ctx["purge_scope"] = scope
        page_ctx["purge_before"] = before_date
        page_ctx["purge_types"] = types
        page_ctx["purge_cats"] = categories
        page_ctx["purge_preview"] = (
            _selective_purge_preview(db, cutoff, types, categories) if (valid and types) else None
        )
        return form_error(request, db, "settings.html", page_ctx,
                          open_modal="purgeConfirmModal",
                          errors={"password": "รหัสผ่านไม่ถูกต้อง"})

    if not types:
        return flash("/settings?tab=purge", "กรุณาเลือกประเภทข้อมูลที่จะลบ", "danger")
    if not valid:
        return flash("/settings?tab=purge", "กรุณาระบุวันที่ให้ถูกต้อง", "danger")

    plan = _selective_purge_plan(db, cutoff, types, categories)
    deleted = {"tickets": 0, "consumables": 0, "assets": 0, "employees": 0}

    if plan["ticket_ids"]:
        # NotificationOutbox.ticket_id also FKs to tickets.id (sent rows are
        # kept for audit, per its docstring) and has no cascade -- without
        # clearing it first, the Ticket delete below 500s on the constraint
        # for any ticket that ever sent a Telegram notification.
        db.query(NotificationOutbox).filter(NotificationOutbox.ticket_id.in_(plan["ticket_ids"])).delete(
            synchronize_session=False
        )
        db.query(TicketEvent).filter(TicketEvent.ticket_id.in_(plan["ticket_ids"])).delete(
            synchronize_session=False
        )
        # TicketKnowledge.source_ticket_id FKs here too (AI Mode's similar-
        # case corpus, indexed from resolved tickets) -- null it out rather
        # than deleting the knowledge row: the whole point of that table is
        # to survive independently of the ticket's own lifecycle, so a
        # purge should detach it, not throw away real repair knowledge.
        db.query(TicketKnowledge).filter(TicketKnowledge.source_ticket_id.in_(plan["ticket_ids"])).update(
            {"source_ticket_id": None}, synchronize_session=False
        )
        # TicketKnowledgeFeedback.viewing_ticket_id FKs here too -- same
        # detach-don't-destroy treatment, since the 👍/👎 itself is still
        # real historical signal about the knowledge row even once the
        # ticket it was viewed from is gone.
        db.query(TicketKnowledgeFeedback).filter(
            TicketKnowledgeFeedback.viewing_ticket_id.in_(plan["ticket_ids"])
        ).update({"viewing_ticket_id": None}, synchronize_session=False)
        # TicketResolutionLog(Revision) FKs here too -- these have no real
        # meaning without their ticket (unlike TicketKnowledge above), so
        # they're deleted outright, not detached.
        log_ids = [
            row[0] for row in
            db.query(TicketResolutionLog.id).filter(TicketResolutionLog.ticket_id.in_(plan["ticket_ids"])).all()
        ]
        if log_ids:
            db.query(TicketResolutionLogRevision).filter(
                TicketResolutionLogRevision.log_id.in_(log_ids)
            ).delete(synchronize_session=False)
        db.query(TicketResolutionLog).filter(TicketResolutionLog.ticket_id.in_(plan["ticket_ids"])).delete(
            synchronize_session=False
        )
        deleted["tickets"] = db.query(Ticket).filter(Ticket.id.in_(plan["ticket_ids"])).delete(
            synchronize_session=False
        )

    if plan["consumable_ids"]:
        db.query(ConsumableIssue).filter(ConsumableIssue.consumable_id.in_(plan["consumable_ids"])).delete(
            synchronize_session=False
        )
        deleted["consumables"] = db.query(Consumable).filter(Consumable.id.in_(plan["consumable_ids"])).delete(
            synchronize_session=False
        )

    if plan["asset_ids"]:
        db.query(AssetHistory).filter(AssetHistory.asset_id.in_(plan["asset_ids"])).delete(
            synchronize_session=False
        )
        deleted["assets"] = db.query(Asset).filter(Asset.id.in_(plan["asset_ids"])).delete(
            synchronize_session=False
        )

    if plan["employee_ids"]:
        # Ticket.employee_id FKs here with no cascade; the IATF audit trail
        # is unaffected because reporter_name/reporter_contact/department/
        # branch are already snapshotted onto the Ticket at creation time --
        # same reasoning as the single-row employees_delete().
        db.query(Ticket).filter(Ticket.employee_id.in_(plan["employee_ids"])).update(
            {"employee_id": None}, synchronize_session=False
        )
        deleted["employees"] = db.query(Employee).filter(Employee.id.in_(plan["employee_ids"])).delete(
            synchronize_session=False
        )

    db.commit()

    if not any(deleted.values()):
        return flash("/settings?tab=purge", "ไม่มีข้อมูลที่ตรงตามเงื่อนไข", "warning")

    parts = []
    if deleted["tickets"]:
        parts.append(f"ใบแจ้งซ่อม {deleted['tickets']} ใบ")
    if deleted["consumables"]:
        parts.append(f"วัสดุสิ้นเปลือง {deleted['consumables']} รายการ")
    if deleted["assets"]:
        parts.append(f"อุปกรณ์ {deleted['assets']} เครื่อง")
    if deleted["employees"]:
        parts.append(f"พนักงาน {deleted['employees']} คน")
    return flash("/settings?tab=purge", "ลบข้อมูลเรียบร้อยแล้ว: " + ", ".join(parts), "success")


@router.post("/settings/auto-purge")
def auto_purge_toggle(
    request: Request, db: Session = Depends(get_db),
    enabled: str = Form(default=""),
):
    require_supervisor(request, db)
    value = "1" if enabled == "1" else "0"
    assignment.set_setting(db, "auto_purge_enabled", value)
    db.commit()
    return flash("/settings?tab=purge", "บันทึกการตั้งค่าแล้ว")


@router.get("/settings/backup-database")
def backup_database(request: Request, db: Session = Depends(get_db)):
    """Stream a full SQL dump of the live database as a downloadable
    .sql.gz — the safe/complete option for disaster recovery or moving to a
    new machine (restores every table, relationship, and setting, unlike
    the per-page Excel exports which only cover their own table).

    Uses mysqldump or pg_dump depending on DATABASE_URL's scheme; SQLite dev
    databases are disposable by design, so they're rejected here.
    """
    require_supervisor(request, db)
    url = urllib.parse.urlparse(get_settings().database_url)
    log = logging.getLogger("uvicorn.error")
    if url.scheme.startswith("mysql"):
        env = {**os.environ, "MYSQL_PWD": url.password or ""}
        cmd = ["mysqldump", "-h", url.hostname or "127.0.0.1",
               "-P", str(url.port or 3306), "-u", url.username or "root",
               "--single-transaction", "--no-tablespaces",
               url.path.lstrip("/")]
    elif url.scheme.startswith("postgres"):
        env = {**os.environ, "PGPASSWORD": url.password or ""}
        cmd = ["pg_dump", "-h", url.hostname or "127.0.0.1",
               "-p", str(url.port or 5432), "-U", url.username or "postgres",
               url.path.lstrip("/")]
    else:
        return flash("/settings?tab=purge",
                     "รองรับเฉพาะฐานข้อมูล MySQL หรือ PostgreSQL เท่านั้น (ไม่ใช่บนเครื่อง dev ที่ใช้ SQLite)",
                     "danger")
    try:
        result = subprocess.run(cmd, env=env, capture_output=True, check=True)
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        detail = exc.stderr.decode(errors="replace") if isinstance(exc, subprocess.CalledProcessError) else str(exc)
        log.error("backup_database failed: %s", detail)
        return flash("/settings?tab=purge", "สำรองข้อมูลล้มเหลว กรุณาลองใหม่หรือติดต่อผู้ดูแลระบบ", "danger")

    filename = f"itasset-backup-{datetime.now():%Y%m%d-%H%M%S}.sql.gz"
    return Response(
        content=gzip.compress(result.stdout),
        media_type="application/gzip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# Generous ceiling for an uploaded backup — this app's DB is tiny (dozens of
# assets), so anything above this is almost certainly a wrong/corrupt file,
# and we read the whole upload into memory before piping it to the client.
_RESTORE_MAX_BYTES = 100 * 1024 * 1024  # 100 MB


@router.post("/settings/restore-database")
def restore_database(
    request: Request, db: Session = Depends(get_db),
    file: UploadFile | None = File(None),
    password: str = Form(""),
):
    """Restore the entire database from an uploaded .sql.gz (or .sql) backup
    produced by /settings/backup-database.

    DESTRUCTIVE: a mysqldump/pg_dump carries DROP TABLE + CREATE for every
    table, so this OVERWRITES all current data — business rows, login
    accounts, and runtime settings alike — with the file's contents; there
    is no undo. Guarded three ways to prevent an accidental restore:
    supervisor-only, the admin must re-enter their own password, and the UI
    forces them to type RESTORE before the button enables. Feeds the dump to
    the `mysql` or `psql` client depending on DATABASE_URL; a dump from the
    *other* engine is detected and rejected up front, and SQLite dev DBs
    aren't supported.

    Sync (not async) on purpose: `subprocess.run` blocks, so FastAPI runs
    this in its threadpool instead of stalling the event loop for the whole
    restore.
    """
    me = require_supervisor(request, db)
    log = logging.getLogger("uvicorn.error")

    # Password gate first — mirrors full-reset. A wrong password reopens the
    # modal with the field marked and does nothing destructive.
    if not verify_password(password, me.password_hash):
        page_ctx = _settings_page_ctx(request, db, "purge")
        return form_error(request, db, "settings.html", page_ctx,
                          open_modal="restoreConfirmModal",
                          errors={"password": "รหัสผ่านไม่ถูกต้อง"})

    filename = (file.filename or "") if file else ""
    if not file or not filename:
        return flash("/settings?tab=purge", "ไม่ได้แนบไฟล์สำรองข้อมูล", "danger")
    if not (filename.lower().endswith(".sql.gz")
            or filename.lower().endswith(".sql")
            or filename.lower().endswith(".gz")):
        return flash("/settings?tab=purge",
                     "ไฟล์ต้องเป็นไฟล์สำรองข้อมูลนามสกุล .sql.gz หรือ .sql เท่านั้น", "danger")

    raw = file.file.read()
    if not raw:
        return flash("/settings?tab=purge", "ไฟล์สำรองข้อมูลว่างเปล่า", "danger")
    if len(raw) > _RESTORE_MAX_BYTES:
        return flash("/settings?tab=purge",
                     f"ไฟล์ใหญ่เกินขีดจำกัด {_RESTORE_MAX_BYTES // (1024 * 1024)} MB", "danger")

    # .sql.gz is gzip-compressed (magic bytes 1f 8b); a plain .sql is used
    # as-is, so a backup renamed or already decompressed still restores.
    if raw[:2] == b"\x1f\x8b":
        try:
            sql = gzip.decompress(raw)
        except (OSError, EOFError) as exc:
            log.error("restore_database gunzip failed: %s", exc)
            return flash("/settings?tab=purge",
                         "ไฟล์สำรองข้อมูลเสียหาย หรือไม่ใช่ไฟล์ .sql.gz ที่ถูกต้อง", "danger")
    else:
        sql = raw

    # Guard against a wrong/garbage upload before touching the DB: a real
    # dump always carries DDL or data statements. Without this, feeding an
    # unrelated file to the client yields a cryptic low-level error (a stray
    # line can even be read as a \connect directive — hence the confusing
    # "Unknown server host ..."), and the scary "restored partially" message
    # fires although nothing actually ran.
    lowered = sql.lower()
    if b"create table" not in lowered and b"insert into" not in lowered:
        return flash("/settings?tab=purge",
                     "ไฟล์นี้ไม่ใช่ไฟล์สำรองข้อมูลที่ถูกต้อง (ไม่พบคำสั่ง SQL เช่น CREATE TABLE) "
                     "— กรุณาเลือกไฟล์ที่ได้จากปุ่ม “ดาวน์โหลดไฟล์สำรองข้อมูล”", "danger")

    # Release our own DB transaction BEFORE the restore runs. The queries
    # above (require_supervisor, verify_password) opened a transaction that
    # holds a shared metadata lock on `users`; the dump's `DROP TABLE users`
    # needs an exclusive MDL and would block on our still-open transaction —
    # which only closes when this request ends, i.e. after the subprocess.
    # That is a self-deadlock (MySQL `lock_wait_timeout` ~ 1 year). Closing
    # here rolls the transaction back and frees the lock so DROP can proceed.
    db.close()

    url = urllib.parse.urlparse(get_settings().database_url)

    # A dump can pass the generic check above yet target the wrong engine —
    # e.g. a PostgreSQL dump fed to the MySQL client fails cryptically (its
    # `\restrict`/`\connect` psql meta-commands even get read as a MySQL \r
    # "reconnect", surfacing as "Unknown server host ..."). Detect the
    # dump's own dialect from its header/body and reject a cross-engine
    # restore up front, whichever direction the mismatch runs.
    head = sql[:8192].lower()
    dump_is_postgres = (b"postgresql database dump" in head
                        or b"\\restrict" in head or b"\\connect" in head
                        or b"pg_catalog" in head)
    # mysqldump always writes "-- MySQL dump ..." as its very first line;
    # ENGINE=InnoDB is MySQL-only CREATE TABLE syntax, checked as a fallback
    # in case the file was re-saved and lost its leading comment lines.
    dump_is_mysql = (b"mysql dump" in head or b"engine=innodb" in sql.lower())

    target_is_postgres = url.scheme.startswith("postgres")
    target_is_mysql = url.scheme.startswith("mysql")

    if dump_is_postgres and target_is_mysql:
        return flash("/settings?tab=purge",
                     "ไฟล์นี้เป็นไฟล์สำรองของ PostgreSQL แต่ระบบใช้ฐานข้อมูล MySQL "
                     "จึงกู้คืนไม่ได้ — กรุณาใช้ไฟล์สำรองที่สร้างจากระบบนี้ (MySQL) เท่านั้น", "danger")
    if dump_is_mysql and target_is_postgres:
        return flash("/settings?tab=purge",
                     "ไฟล์นี้เป็นไฟล์สำรองของ MySQL แต่ระบบใช้ฐานข้อมูล PostgreSQL "
                     "จึงกู้คืนไม่ได้ — กรุณาใช้ไฟล์สำรองที่สร้างจากระบบนี้ (PostgreSQL) เท่านั้น", "danger")

    if target_is_mysql:
        env = {**os.environ, "MYSQL_PWD": url.password or ""}
        cmd = ["mysql", "-h", url.hostname or "127.0.0.1",
               "-P", str(url.port or 3306), "-u", url.username or "root",
               url.path.lstrip("/")]
    elif target_is_postgres:
        env = {**os.environ, "PGPASSWORD": url.password or ""}
        cmd = ["psql", "-h", url.hostname or "127.0.0.1",
               "-p", str(url.port or 5432), "-U", url.username or "postgres",
               "-v", "ON_ERROR_STOP=1", url.path.lstrip("/")]
    else:
        return flash("/settings?tab=purge",
                     "รองรับเฉพาะฐานข้อมูล MySQL หรือ PostgreSQL เท่านั้น (ไม่ใช่บนเครื่อง dev ที่ใช้ SQLite)",
                     "danger")

    try:
        subprocess.run(cmd, env=env, input=sql, capture_output=True, check=True)
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        if isinstance(exc, subprocess.CalledProcessError):
            detail = (f"rc={exc.returncode} "
                      f"stderr={exc.stderr.decode(errors='replace')!r} "
                      f"stdout={exc.stdout.decode(errors='replace')[:800]!r} "
                      f"dump_head={sql[:200]!r}")
        else:
            detail = str(exc)
        log.error("restore_database failed: %s", detail)
        return flash("/settings?tab=purge",
                     "กู้คืนข้อมูลล้มเหลว ฐานข้อมูลอาจถูกกู้คืนเพียงบางส่วน กรุณาตรวจสอบหรือติดต่อผู้ดูแลระบบ", "danger")

    # The dump replaces the users table too, so the current session may now
    # point at a changed/removed account — tell them to sign in again.
    return flash("/settings?tab=purge",
                 "กู้คืนข้อมูลจากไฟล์สำรองเรียบร้อยแล้ว — หากข้อมูลบัญชีเข้าระบบเปลี่ยนไป กรุณาออกจากระบบแล้วเข้าใหม่", "success")


def _full_reset_preview(db: Session) -> dict:
    return {
        "employee_count": db.query(func.count(Employee.id)).scalar() or 0,
        "asset_count": db.query(func.count(Asset.id)).scalar() or 0,
        "ticket_count": db.query(func.count(Ticket.id)).scalar() or 0,
        "consumable_count": db.query(func.count(Consumable.id)).scalar() or 0,
    }


@router.post("/settings/full-reset")
def settings_full_reset(
    request: Request, db: Session = Depends(get_db),
    password: str = Form(""),
    include_options: str = Form(default=""),
):
    """Wipe every business-data table clean (employees, assets, tickets,
    consumables, notifications) so the system can start fresh after
    testing — tables/schema stay intact, only rows are removed. Login
    accounts and runtime settings are never touched. Deletion order
    respects every FK (Ticket/AssetHistory/ConsumableIssue before the
    Asset/Employee/Consumable rows they point at) — see CLAUDE.md.
    """
    me = require_supervisor(request, db)
    if not verify_password(password, me.password_hash):
        page_ctx = _settings_page_ctx(request, db, "purge")
        return form_error(request, db, "settings.html", page_ctx,
                          open_modal="fullResetConfirmModal",
                          errors={"password": "รหัสผ่านไม่ถูกต้อง"})

    db.query(NotificationOutbox).delete(synchronize_session=False)
    db.query(Notification).delete(synchronize_session=False)
    db.query(TicketEvent).delete(synchronize_session=False)
    # Same reasoning as the selective purge: detach, don't cascade-delete,
    # the AI knowledge corpus -- it's designed to outlive individual tickets.
    db.query(TicketKnowledge).update({"source_ticket_id": None}, synchronize_session=False)
    db.query(TicketKnowledgeFeedback).update({"viewing_ticket_id": None}, synchronize_session=False)
    db.query(TicketResolutionLogRevision).delete(synchronize_session=False)
    db.query(TicketResolutionLog).delete(synchronize_session=False)
    db.query(Ticket).delete(synchronize_session=False)
    db.query(ConsumableIssue).delete(synchronize_session=False)
    db.query(Consumable).delete(synchronize_session=False)
    db.query(AssetHistory).delete(synchronize_session=False)
    db.query(Asset).delete(synchronize_session=False)
    db.query(Employee).delete(synchronize_session=False)
    if include_options == "1":
        db.query(Department).delete(synchronize_session=False)
        db.query(Branch).delete(synchronize_session=False)
        db.query(Antivirus).delete(synchronize_session=False)
        db.query(TicketTopic).delete(synchronize_session=False)
    db.commit()
    return flash("/settings?tab=purge",
                 "ล้างข้อมูลทั้งหมดเรียบร้อยแล้ว พร้อมเริ่มใส่ข้อมูลใหม่", "success")


# --- assets ----------------------------------------------------------------
@router.get("/assets", response_class=HTMLResponse)
def assets_list(
    request: Request, db: Session = Depends(get_db),
    type: str | None = None, status: str | None = None,
    department: str | None = None, branch: str | None = None,
    q: str | None = None,
    # 'all' = every asset, sorted by AV expiry ascending; a specific brand
    # name (from the Antivirus options table) additionally filters to that
    # brand. Either value switches the sort order (see below).
    av: str | None = None,
    warranty: str | None = None,   # 'warn' = expires <=30 days (not yet), 'expired' = past
    stale: str | None = None,      # '1' = last_sync > 60 days ago
    page: int = 1,
):
    today = date.today()
    stale_cutoff = datetime.utcnow() - timedelta(days=60)
    warn_cutoff = today + timedelta(days=30)

    # Pull each asset with its open-ticket count in one query so the row
    # can show a "ซ่อมอยู่" badge without N+1 lookups.
    open_states = list(TicketStatus.OPEN_STATES)
    open_ticket_count = (
        func.coalesce(func.count(Ticket.id), 0).label("open_count")
    )
    query = (
        db.query(Asset, open_ticket_count)
        .outerjoin(
            Ticket,
            (Ticket.asset_id == Asset.id) & (Ticket.status.in_(open_states)),
        )
        .group_by(Asset.id)
    )
    if type:
        query = query.filter(Asset.asset_type == type)
    if status:
        query = query.filter(Asset.status == status)
    else:
        # PENDING assets live in the inbox until admin approves them, so
        # they shouldn't clutter the default list. Explicit status filter
        # (?status=Pending) still works.
        query = query.filter(Asset.status != AssetStatus.PENDING)
    if department or branch:
        # Department / branch live on Employee now, so we need a join.
        query = query.join(Employee, Asset.employee_id == Employee.id)
        if department:
            query = query.filter(Employee.department == department)
        if branch:
            query = query.filter(Employee.branch == branch)
    if av and av != "all":
        query = query.filter(Asset.antivirus == av)
    if warranty == "warn":
        query = query.filter(
            Asset.warranty_expiry.isnot(None),
            Asset.warranty_expiry >= today,
            Asset.warranty_expiry <= warn_cutoff,
        )
    elif warranty == "expired":
        query = query.filter(
            Asset.warranty_expiry.isnot(None),
            Asset.warranty_expiry < today,
        )
    if stale == "1":
        query = query.filter(
            Asset.last_sync.isnot(None),
            Asset.last_sync < stale_cutoff,
        )
    if q:
        like = f"%{q}%"
        # outer-join Employee for the name search
        query = query.outerjoin(Employee, Asset.employee_id == Employee.id).filter(
            or_(
                Asset.device_code.ilike(like),
                Asset.serial_number.ilike(like),
                Employee.name.ilike(like),
                Asset.pc_name.ilike(like),
                Asset.brand.ilike(like),
                Asset.model.ilike(like),
            )
        )

    # Picking an Antivirus filter (brand or "all") swaps the default sort
    # (type -> device code) for nearest-AV-expiry-first -- ascending date
    # order surfaces already-expired rows (older dates) before soon-to-expire
    # ones, so one sort covers both "already died" and "about to die".
    # Same idea for the warranty filter, on its own field.
    if av:
        order = (*_nulls_last(Asset.antivirus_expiry), Asset.id)
    elif warranty:
        order = (*_nulls_last(Asset.warranty_expiry), Asset.id)
    else:
        order = (Asset.asset_type, Asset.device_code, Asset.id)
    rows, pagination = paginate(
        query.order_by(*order),
        page=page, per_page=50,
    )
    departments = [d.name for d in db.query(Department).order_by(Department.name).all()]
    branches = [b.name for b in db.query(Branch).order_by(Branch.name).all()]
    antiviruses = [a.name for a in db.query(Antivirus).order_by(Antivirus.name).all()]
    # ALL types (including disabled), same "filter bar shows everything so
    # old rows stay filterable" rule branches/departments already use --
    # ctx()'s own ASSET_TYPES is enabled-only (the asset-form picker), which
    # would silently hide a since-disabled type from this filter dropdown.
    all_asset_types = [t.name for t in db.query(AssetTypeOption)
                        .order_by(AssetTypeOption.sort_order, AssetTypeOption.name).all()]
    filters = {"type": type, "status": status, "department": department,
               "branch": branch, "q": q, "av": av, "warranty": warranty,
               "stale": stale}
    return templates.TemplateResponse(
        "assets_list.html",
        ctx(request, db, rows=rows, departments=departments, branches=branches,
            antiviruses=antiviruses, all_asset_types=all_asset_types,
            filters=filters,
            pagination=pagination,
            page_query=build_query_string(filters),
            today=today),
    )


def _employees_for_picker(db: Session):
    """Active employees + how many assets they already own.

    The asset_form / inbox templates show this count next to each name so
    the admin sees ‘⚠ มี 3 เครื่องอยู่แล้ว’ before silently piling another
    asset onto the same person.
    """
    asset_count = func.count(Asset.id).label("asset_count")
    rows = (db.query(Employee, asset_count)
            .outerjoin(Asset, (Asset.employee_id == Employee.id)
                              & (Asset.status != AssetStatus.PENDING))
            .filter(Employee.is_active.is_(True))
            .group_by(Employee.id)
            .order_by(Employee.name)
            .all())
    out = []
    for emp, n in rows:
        emp.asset_count = int(n or 0)   # transient attr, template-only
        out.append(emp)
    return out


@router.get("/assets/new", response_class=HTMLResponse)
def asset_new_form(request: Request, db: Session = Depends(get_db)):
    # Default the "ประเภทอุปกรณ์" select to whatever type was added most
    # recently (system-wide, not per-admin) rather than always "PC" --
    # bulk-entering a batch of the same equipment is the common case.
    last_type = (
        db.query(Asset.asset_type)
        .order_by(Asset.id.desc())
        .filter(Asset.asset_type.isnot(None))
        .first()
    )
    default_asset_type = last_type[0] if last_type else AssetType.PC
    return templates.TemplateResponse(
        "asset_form.html",
        ctx(request, db, asset=None, mode="new",
            employees=_employees_for_picker(db),
            default_asset_type=default_asset_type,
            antiviruses=db.query(Antivirus).order_by(Antivirus.name).all()),
    )


# --- Pending-assets inbox -------------------------------------------------
# Collector-created assets land in PENDING. Admin clears the inbox by
# approving (keep current assignment) / marking-as-stock (clear employee,
# set Available) / rejecting (delete). Until approved they don't appear
# in the main /assets list.
def _assets_inbox_ctx(db: Session) -> dict:
    rows = (
        db.query(Asset)
        .filter(Asset.status == AssetStatus.PENDING)
        .order_by(*_nulls_last(Asset.last_sync, "desc"), Asset.id.desc())
        .all()
    )
    active_branches = db.query(Branch).filter(Branch.enabled == True).order_by(Branch.name).all()
    return dict(rows=rows, employees=_employees_for_picker(db), active_branches=active_branches)


@router.get("/assets/inbox", response_class=HTMLResponse)
def assets_inbox(request: Request, db: Session = Depends(get_db)):
    assignment.mark_notifications_read_by_link(
        db, request.session.get("user_id"), "/assets/inbox",
    )
    db.commit()
    return templates.TemplateResponse(
        "assets_inbox.html", ctx(request, db, **_assets_inbox_ctx(db)),
    )


@router.post("/assets/inbox/action")
async def assets_inbox_action(request: Request, db: Session = Depends(get_db)):
    """Bulk action for PENDING assets.

    Two explicit "approve" actions resolve the P0 footgun from critique
    R1 (single Approve button silently overwrote collector-guessed users
    when a bulk_employee_id was set):

      - `approve_as_collected`: keep whatever user the collector reported
        (a.employee_id stays as-is). bulk_employee_id IGNORED.
      - `approve_with_emp`: overwrite a.employee_id with bulk_employee_id
        for every selected row. Requires bulk_employee_id non-empty.
      - `approve`: legacy alias — same as approve_as_collected when no
        bulk_employee_id, same as approve_with_emp when set. Kept so old
        forms don't break.
      - `stock`: clear employee_id, status=Available. bulk_employee_id IGNORED.
      - `reject`: hard delete. bulk_employee_id IGNORED.

    Returns flash with n_done + n_skipped (race rows).
    """
    form = await request.form()
    action = (form.get("action") or "").strip()
    ids_raw = form.getlist("ids")
    ids = [int(x) for x in ids_raw if str(x).strip().isdigit()]
    log = logging.getLogger("uvicorn.error")
    if not ids:
        return flash("/assets/inbox", "ไม่ได้เลือกอุปกรณ์", "warning")

    bulk_eid_raw = (form.get("bulk_employee_id") or "").strip()
    bulk_eid = int(bulk_eid_raw) if bulk_eid_raw.isdigit() else None

    if action == "approve_with_emp" and not bulk_eid:
        return flash("/assets/inbox",
                     "ต้องเลือกผู้ใช้ก่อนกด ‘อนุมัติ + ผูกกับผู้ใช้’", "warning")

    actor = request.session.get("user", "web")
    n_done = 0
    n_skipped = 0
    for aid in ids:
        a = db.get(Asset, aid)
        if not a:
            log.warning("assets_inbox_action: id %s not found (action=%s, ids=%s)", aid, action, ids)
            n_skipped += 1
            continue
        # Reject is an explicit user intent (modal + typed DELETE confirmation),
        # so it bypasses the PENDING status check -- otherwise a stale inbox
        # page that had a row approved in another tab would skip the row here
        # and the admin would think "lบไม่ได้" when actually they could just
        # discard whatever's left. Approve paths still gate on PENDING because
        # accidentally promoting an already-active asset would be silent.
        if action == "reject":
            db.delete(a); n_done += 1
            continue
        if a.status != AssetStatus.PENDING:
            log.warning("assets_inbox_action: id %s status=%r not PENDING (action=%s, ids=%s)",
                       aid, a.status, action, ids)
            n_skipped += 1
            continue
        before = asset_snapshot(a)
        if action == "approve_as_collected":
            a.status = AssetStatus.ACTIVE if a.employee_id else AssetStatus.AVAILABLE
        elif action == "approve_with_emp":
            a.employee_id = bulk_eid
            a.status = AssetStatus.ACTIVE
        elif action == "approve":  # legacy
            if bulk_eid:
                a.employee_id = bulk_eid
            a.status = AssetStatus.ACTIVE if a.employee_id else AssetStatus.AVAILABLE
        elif action == "stock":
            a.employee_id = None
            a.status = AssetStatus.AVAILABLE
        else:
            log.warning("assets_inbox_action: id %s unrecognized action=%r (ids=%s)", aid, action, ids)
            n_skipped += 1
            continue
        # Auto-fill device_code only when this asset never had one and it
        # now has an owner to derive a department from -- collector
        # submissions never set a tag, so this is the main place new
        # PENDING assets actually get one on approval.
        if not a.device_code and a.employee_id:
            emp = db.get(Employee, a.employee_id)
            if emp:
                a.device_code = _next_device_code(db, emp.department)
                # Flush (not commit) so the next asset in this same batch --
                # if it's a different PENDING row for the same department --
                # sees this code as taken. The session has autoflush=False,
                # so without this, _next_device_code()'s query wouldn't see
                # an uncommitted sibling's assignment and could hand out
                # the same code twice in one bulk-approve request.
                db.flush()
        log_asset_changes(db, a, before, actor=actor)
        n_done += 1
    db.commit()
    label_map = {
        "approve_as_collected": "อนุมัติตามที่โปรแกรมเก็บข้อมูลแจ้ง",
        "approve_with_emp":     "อนุมัติและผูกกับผู้ใช้",
        "approve":              "อนุมัติ",
        "stock":                "เก็บเข้าสต็อก",
        "reject":               "ปฏิเสธและลบ",
    }
    label = label_map.get(action, "ดำเนินการ")
    msg = f"{label} {n_done} เครื่อง"
    if n_skipped:
        msg += f" — ข้าม {n_skipped} เครื่อง (อาจถูกอนุมัติโดยคนอื่นแล้ว)"
    return flash("/assets/inbox", msg, "success" if n_done else "warning")


@router.get("/assets/export.xlsx")
def assets_export(db: Session = Depends(get_db)):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "IT Assets"
    ws.append(EXPORT_HEADERS)
    query = db.query(Asset).order_by(Asset.asset_type, Asset.device_code, Asset.id).all()
    for i, a in enumerate(query, start=1):
        emp = a.employee
        ws.append([_xlsx_safe(v) for v in [
            i,
            a.status or "", a.asset_type or "", a.device_code or "",
            (emp.name if emp else ""), (emp.department if emp else ""),
            (emp.branch if emp else ""),
            (emp.email if emp else ""), (emp.phone if emp else ""),
            a.brand or "", a.model or "", a.serial_number or "",
            a.cpu or "", a.cpu_gen or "", a.ram or "",
            a.storage_type or "", a.storage_capacity or "", a.os or "",
            _fmt_date(a.antivirus_expiry), a.antivirus_renewal_count or "",
            _fmt_date(a.purchase_date), _fmt_date(a.warranty_expiry),
            a.remote_id or "", a.supplier or "",
        ]])
    widths = [6, 10, 12, 18, 22, 14, 14, 26, 16, 14, 22, 22, 24, 8, 8, 12, 14,
              22, 16, 8, 14, 16, 14, 36]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
    ws.freeze_panes = "A2"

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return Response(
        content=buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="it-assets.xlsx"'},
    )


def _asset_detail_ctx(db: Session, asset: Asset) -> dict:
    history = (
        db.query(AssetHistory)
        .filter(AssetHistory.asset_id == asset.id)
        .order_by(AssetHistory.created_at.desc())
        .all()
    )
    active_branches = db.query(Branch).filter(Branch.enabled == True).order_by(Branch.name).all()
    consumables = db.query(Consumable).order_by(Consumable.category, Consumable.name).all()
    consumable_issues = (
        db.query(ConsumableIssue)
        .filter(ConsumableIssue.asset_id == asset.id)
        .order_by(ConsumableIssue.issued_at.desc())
        .all()
    )
    return dict(asset=asset, history=history, employees=_employees_for_picker(db),
                active_branches=active_branches, consumables=consumables,
                consumable_issues=consumable_issues)


@router.get("/assets/{asset_id}", response_class=HTMLResponse)
def asset_detail(asset_id: int, request: Request, db: Session = Depends(get_db),
                 back: str | None = None):
    asset = db.get(Asset, asset_id)
    if not asset:
        return RedirectResponse("/assets?msg=ไม่พบอุปกรณ์&kind=danger", status_code=303)
    assignment.mark_notifications_read_by_link(
        db, request.session.get("user_id"), f"/assets/{asset_id}",
    )
    db.commit()
    return templates.TemplateResponse(
        "asset_detail.html", ctx(request, db, back=back or "", **_asset_detail_ctx(db, asset)),
    )


@router.get("/assets/{asset_id}/edit", response_class=HTMLResponse)
def asset_edit_form(asset_id: int, request: Request, db: Session = Depends(get_db),
                    back: str | None = None):
    asset = db.get(Asset, asset_id)
    if not asset:
        return RedirectResponse("/assets?msg=ไม่พบอุปกรณ์&kind=danger", status_code=303)
    return templates.TemplateResponse(
        "asset_form.html",
        ctx(request, db, asset=asset, mode="edit", back=back or "",
            employees=_employees_for_picker(db),
            antiviruses=db.query(Antivirus).order_by(Antivirus.name).all()),
    )


# Field names accepted from the asset form. Person-level fields are now on
# Employee and handled via /assets/{id}/release|/transfer instead of edited
# inline on the asset row.
_ASSET_TEXT_FIELDS = (
    "status", "asset_type", "device_code", "brand", "model", "serial_number",
    "cpu", "cpu_gen", "ram", "storage_type", "storage_capacity", "os",
    "antivirus", "remote_id", "supplier", "pc_name",
)
_ASSET_DATE_FIELDS = ("antivirus_expiry", "purchase_date", "warranty_expiry")


def _next_device_code(db: Session, department: str | None) -> str | None:
    """Auto-generate the next free asset tag ("PL-001", "PL-002", ...) for a
    department's configured Department.code_prefix.

    Fills gaps left by deleted assets instead of always incrementing past
    them -- e.g. if PL-002 was freed up because that asset row was deleted,
    the next generated code is PL-002 again, not PL-006. This is
    deliberate: admins use the sequence to eyeball roughly how many seats
    a department has, so burning through numbers on every add/delete
    inflates that count for no reason. Reassigning an *existing* coded
    asset to a different employee (Transfer) never calls this -- the tag
    stays with the physical machine regardless of who's using it now.

    Returns None when the department has no prefix configured (or no
    department at all) -- caller leaves device_code exactly as submitted
    in that case, no forced auto-generation.
    """
    if not department:
        return None
    dept = db.query(Department).filter(Department.name == department).first()
    prefix = (dept.code_prefix or "").strip() if dept else ""
    if not prefix:
        return None
    taken = {
        code for (code,) in db.query(Asset.device_code)
        .filter(Asset.device_code.like(f"{prefix}-%"))
        .all()
    }
    n = 1
    while f"{prefix}-{n:03d}" in taken:
        n += 1
    return f"{prefix}-{n:03d}"


def _apply_asset_form(asset: Asset, form: dict, db: Session | None = None) -> str | None:
    """Apply text/date/employee fields from a posted form.

    Returns a violation message instead of applying changes when the form
    tries to silently re-assign an already-owned asset to a *different*
    employee. The caller (edit handler) flashes the message and bails;
    admin must explicitly /release (back to stock) or /transfer first.
    Clearing the employee (release intent) is always allowed.
    """
    eid_raw = form.get("employee_id")
    new_eid = int(eid_raw) if eid_raw and str(eid_raw).isdigit() else None
    if (asset.id is not None
            and asset.employee_id
            and new_eid
            and new_eid != asset.employee_id):
        return ("อุปกรณ์นี้ผูกกับพนักงานคนอื่นอยู่แล้ว — "
                "ใช้ปุ่ม ‘ปลด’ หรือ ‘ย้าย’ ก่อนเปลี่ยนผู้ใช้")

    for k in _ASSET_TEXT_FIELDS:
        v = form.get(k)
        setattr(asset, k, v.strip() or None if isinstance(v, str) else v)
    for k in _ASSET_DATE_FIELDS:
        setattr(asset, k, parse_date(form.get(k)))
    asset.employee_id = new_eid
    # Auto-fill device_code only when the admin left it blank -- an
    # explicitly typed code always wins, matching how the field behaved
    # before auto-generation existed.
    if db is not None and not asset.device_code and new_eid:
        emp = db.get(Employee, new_eid)
        if emp:
            asset.device_code = _next_device_code(db, emp.department)
    return None


def _override_renewal_count(asset: Asset, form: dict) -> None:
    """Apply manual antivirus_renewal_count from the form. Called *after*
    log_asset_changes so any auto-bump from a forward expiry change happens
    first; the explicit number from the form then wins."""
    raw = form.get("antivirus_renewal_count")
    if raw is not None and str(raw).strip() != "":
        try:
            n = int(raw)
            if n >= 0:
                asset.antivirus_renewal_count = n
        except (TypeError, ValueError):
            pass


@router.post("/assets/new")
async def asset_new_submit(request: Request, db: Session = Depends(get_db)):
    form = dict(await request.form())
    asset = Asset()
    _apply_asset_form(asset, form, db)  # asset.id is None → guard cannot trigger
    if not asset.status:
        asset.status = AssetStatus.ACTIVE if asset.employee_id else AssetStatus.AVAILABLE
    if not asset.asset_type:
        asset.asset_type = AssetType.OTHER
    db.add(asset)
    db.flush()  # so AssetHistory rows can reference asset.id
    log_asset_changes(db, asset, before=None,
                      actor=request.session.get("user", "web"))
    _override_renewal_count(asset, form)
    db.commit()
    return RedirectResponse(f"/assets/{asset.id}?msg=บันทึกแล้ว&kind=success",
                            status_code=303)


@router.post("/assets/{asset_id}/edit")
async def asset_edit_submit(asset_id: int, request: Request,
                            db: Session = Depends(get_db)):
    asset = db.get(Asset, asset_id)
    if not asset:
        return RedirectResponse("/assets?msg=ไม่พบอุปกรณ์&kind=danger", status_code=303)
    before = asset_snapshot(asset)
    form = dict(await request.form())
    back = (form.get("back") or "").strip()
    detail_url = f"/assets/{asset_id}" + (f"?back={urllib.parse.quote(back)}" if back else "")
    violation = _apply_asset_form(asset, form, db)
    if violation:
        return flash(detail_url, violation, "warning")
    log_asset_changes(db, asset, before,
                      actor=request.session.get("user", "web"))
    db.commit()
    return flash(detail_url, "บันทึกแล้ว")


@router.post("/assets/{asset_id}/renew-antivirus")
async def asset_renew_antivirus(asset_id: int, request: Request,
                                 db: Session = Depends(get_db)):
    """Dedicated action for the "ต่ออายุ" button on the edit page -- pick a
    new expiry date and confirm, done in one step. Deliberately independent
    of _apply_asset_form()/asset_edit_submit(): that route re-applies every
    text/date field present in the posted form, so a small form carrying
    only antivirus_expiry would null out brand/model/serial/etc. This route
    touches only antivirus_expiry + antivirus_renewal_count + one
    AssetHistory row -- the same increment-and-log semantics
    log_asset_changes() already applies when antivirus_expiry is edited
    forward through the general form, just without the client-side hidden
    counter + _override_renewal_count() that used to duplicate (and could
    silently desync from) that logic. See "Antivirus renewal" in CLAUDE.md.

    Supervisors get two extra freedoms admins don't (per explicit user
    decision, mirroring the existing "manual ticket assignment" supervisor
    split): the button has no date-proximity lock (template-side), and here
    server-side, a supervisor may (a) pick a date that isn't after the
    current expiry, and (b) submit an explicit `renewal_count` that
    overwrites the stored count outright (up or down) instead of the
    ordinary +1 -- both meant as a direct way to fix a mistaken renewal
    without having to touch the database by hand. An admin gets neither:
    the date must move forward and the count always just increments by 1.
    """
    asset = db.get(Asset, asset_id)
    if not asset:
        return RedirectResponse("/assets?msg=ไม่พบอุปกรณ์&kind=danger", status_code=303)
    form = dict(await request.form())
    back = (form.get("back") or "").strip()
    edit_url = f"/assets/{asset_id}/edit" + (f"?back={urllib.parse.quote(back)}" if back else "")

    new_expiry = parse_date(form.get("new_expiry"))
    if not new_expiry:
        return flash(edit_url, "กรุณาระบุวันหมดอายุใหม่ที่ถูกต้อง", "warning")

    is_supervisor = request.session.get("role") == UserRole.SUPERVISOR
    old_expiry = asset.antivirus_expiry
    if not is_supervisor and old_expiry and new_expiry <= old_expiry:
        return flash(edit_url, "วันหมดอายุใหม่ต้องอยู่หลังวันหมดอายุเดิม", "warning")

    asset.antivirus_expiry = new_expiry

    explicit_count = None
    if is_supervisor:
        raw_count = (form.get("renewal_count") or "").strip()
        if raw_count != "":
            try:
                explicit_count = int(raw_count)
            except ValueError:
                return flash(edit_url, "จำนวนครั้งที่ต่ออายุไม่ถูกต้อง", "warning")
            if explicit_count < 0:
                return flash(edit_url, "จำนวนครั้งที่ต่ออายุต้องไม่ติดลบ", "warning")

    asset.antivirus_renewal_count = (
        explicit_count if explicit_count is not None
        else (asset.antivirus_renewal_count or 0) + 1
    )
    db.add(AssetHistory(
        asset_id=asset.id, type=AssetEventType.AV_RENEWAL,
        summary=(f"ต่ออายุ AV: {old_expiry or '(ไม่เคยตั้ง)'} → {new_expiry} "
                 f"(ครั้งที่ {asset.antivirus_renewal_count})"),
        actor=request.session.get("user", "web"),
    ))
    db.commit()
    return flash(edit_url, f"ต่ออายุ Antivirus เรียบร้อย (ครั้งที่ {asset.antivirus_renewal_count})")


@router.post("/assets/{asset_id}/release")
def asset_release(asset_id: int, request: Request, db: Session = Depends(get_db),
                  note: str = Form(""), back: str = Form("")):
    """Hand the device back to stock. Clears the employee link, flips status
    to Available, logs the reason into AssetHistory."""
    detail_url = f"/assets/{asset_id}" + (f"?back={urllib.parse.quote(back)}" if back else "")
    asset = db.get(Asset, asset_id)
    if not asset:
        return flash("/assets", "ไม่พบอุปกรณ์", "danger")
    if not asset.employee_id:
        return form_error(request, db, "asset_detail.html", _asset_detail_ctx(db, asset),
                          open_modal="releaseModal",
                          values={"note": note}, warning="อุปกรณ์นี้ยังไม่ได้ผูกกับใครอยู่แล้ว")
    before = asset_snapshot(asset)
    asset.employee_id = None
    asset.status = AssetStatus.AVAILABLE
    log_asset_changes(db, asset, before,
                      actor=request.session.get("user", "web"),
                      extra_note=note.strip() or None)
    db.commit()
    return flash(detail_url, "ปลดอุปกรณ์ออกจากผู้ใช้แล้ว")


@router.post("/assets/{asset_id}/transfer")
def asset_transfer(asset_id: int, request: Request, db: Session = Depends(get_db),
                   employee_id: str = Form(""), note: str = Form(""), back: str = Form("")):
    """Hand the device to a different (existing) employee."""
    detail_url = f"/assets/{asset_id}" + (f"?back={urllib.parse.quote(back)}" if back else "")
    asset = db.get(Asset, asset_id)
    if not asset:
        return flash("/assets", "ไม่พบอุปกรณ์", "danger")
    values = {"employee_id": employee_id, "note": note}
    if not employee_id.strip().isdigit():
        return form_error(request, db, "asset_detail.html", _asset_detail_ctx(db, asset),
                          open_modal="transferModal",
                          errors={"employee_id": "กรุณาเลือกพนักงานปลายทาง"}, values=values)
    target = db.get(Employee, int(employee_id))
    if not target or not target.is_active:
        return flash("/assets", "ไม่พบอุปกรณ์หรือพนักงาน", "danger")
    if asset.employee_id == target.id:
        return form_error(request, db, "asset_detail.html", _asset_detail_ctx(db, asset),
                          open_modal="transferModal", values=values,
                          warning="อุปกรณ์ผูกกับคนนี้อยู่แล้ว")
    before = asset_snapshot(asset)
    asset.employee_id = target.id
    if asset.status == AssetStatus.AVAILABLE:
        asset.status = AssetStatus.ACTIVE
    # Only auto-fill when this asset never had a tag -- Transfer must never
    # regenerate an *existing* code just because the owner changed; the tag
    # identifies the physical machine, not whoever's using it right now.
    if not asset.device_code:
        asset.device_code = _next_device_code(db, target.department)
    log_asset_changes(db, asset, before,
                      actor=request.session.get("user", "web"),
                      extra_note=note.strip() or None)
    db.commit()
    return flash(detail_url, f"ย้ายอุปกรณ์ให้ {target.name} แล้ว")


@router.post("/assets/{asset_id}/issue-consumable")
async def asset_issue_consumable(asset_id: int, request: Request, db: Session = Depends(get_db)):
    """Issue one or more consumables to the employee currently using this
    asset in a single batch -- one ConsumableIssue row per line, all linked
    via asset_id for the "what has this machine consumed" history/report."""
    asset = db.get(Asset, asset_id)
    if not asset:
        return flash("/assets", "ไม่พบอุปกรณ์", "danger")
    if not asset.employee:
        return flash(f"/assets/{asset_id}",
                     "เครื่องนี้ยังไม่มีผู้ใช้งาน — มอบหมายให้พนักงานก่อนจึงเบิกวัสดุได้", "danger")

    form = await request.form()
    consumable_ids = form.getlist("consumable_id")
    qtys = form.getlist("qty")
    note = form.get("note", "").strip() or None
    issued_to = asset.employee.name
    department = asset.employee.department

    issued_items = []
    errors = []
    for cid_raw, qty_raw in zip(consumable_ids, qtys):
        cid_raw = (cid_raw or "").strip()
        if not cid_raw:
            continue  # blank row left over from a removed line
        try:
            cid, qty = int(cid_raw), int(qty_raw)
        except ValueError:
            continue
        if qty <= 0:
            continue
        item = db.get(Consumable, cid)
        if not item:
            continue
        if item.stock_qty < qty:
            errors.append(f"{item.name}: สต็อกไม่พอ (เหลือ {item.stock_qty})")
            continue
        item.stock_qty -= qty
        db.add(ConsumableIssue(
            consumable_id=item.id, asset_id=asset.id,
            issued_to=issued_to, department=department,
            qty=qty, note=note,
            issued_by=request.session.get("user", "web"),
        ))
        issued_items.append(f"{item.name} × {qty}")

    if not issued_items and not errors:
        return form_error(request, db, "asset_detail.html", _asset_detail_ctx(db, asset),
                          open_modal="issueConsumableModal", warning="กรุณาเลือกอย่างน้อย 1 รายการ")

    db.commit()
    parts = []
    if issued_items:
        parts.append(f"เบิก {', '.join(issued_items)} ให้ {issued_to} แล้ว")
    if errors:
        parts.append("ข้าม: " + "; ".join(errors))
    return flash(f"/assets/{asset_id}", " — ".join(parts),
                 "success" if issued_items else "warning")


@router.post("/assets/{asset_id}/delete")
def asset_delete(asset_id: int, db: Session = Depends(get_db), back: str = Form("")):
    list_url = "/assets" + (f"?{back}" if back else "")
    detail_url = f"/assets/{asset_id}" + (f"?back={urllib.parse.quote(back)}" if back else "")
    asset = db.get(Asset, asset_id)
    if not asset:
        return flash(list_url, "ไม่พบอุปกรณ์", "danger")
    # Ticket.asset_id / ConsumableIssue.asset_id FK to assets.id with no
    # cascade -- hard-deleting an asset with either would 500 on the
    # constraint. Block instead, same pattern as employees_delete.
    has_tickets = db.query(Ticket.id).filter(Ticket.asset_id == asset_id).first() is not None
    has_issues = db.query(ConsumableIssue.id).filter(ConsumableIssue.asset_id == asset_id).first() is not None
    if has_tickets or has_issues:
        return flash(detail_url,
                     "ลบไม่ได้ — เครื่องนี้มีประวัติใบแจ้งซ่อมหรือการเบิกวัสดุผูกอยู่ (เก็บไว้เพื่อรักษาประวัติ)",
                     "danger")
    db.delete(asset)
    db.commit()
    return flash(list_url, "ลบเรียบร้อย")


# --- Excel export ----------------------------------------------------------
EXPORT_HEADERS = [
    "ลำดับ", "Status", "Asset Type", "Device Code", "Assigned User", "Department",
    "Branch", "Email", "Phone Number", "Brand", "Model", "Serial Number",
    "CPU", "Gen", "RAM", "Storage Type", "Storage Capacity", "OS",
    "Antivirus Expiry", "Antivirus Count", "Purchase Date", "Warranty Expiry",
    "Remote ID", "Supplier",
]


def _fmt_date(d) -> str:
    if isinstance(d, datetime):
        return d.strftime("%Y-%m-%d")
    if isinstance(d, date):
        return d.strftime("%Y-%m-%d")
    return ""


def _xlsx_safe(value):
    """Strip control characters openpyxl rejects as invalid XML 1.0 content.
    Multi-drive `storage`/`storage_capacity` strings from WMI occasionally
    carry a stray control byte from a bad/OEM drive's serial or model field
    -- ws.append() raises IllegalCharacterError and 500s the whole export
    otherwise (hit in production on a genuine hardware report)."""
    if isinstance(value, str):
        return ILLEGAL_CHARACTERS_RE.sub("", value)
    return value


# Old /reporters URL folded into /employees
@router.get("/reporters")
def reporters_redirect():
    return RedirectResponse("/employees", status_code=303)


def _employees_page_ctx(db: Session, q: str | None = None,
                        department: str | None = None,
                        branch: str | None = None) -> dict:
    query = db.query(Employee)
    if q:
        query = query.filter(Employee.name.ilike(f"%{q}%"))
    if department:
        query = query.filter(Employee.department == department)
    if branch:
        query = query.filter(Employee.branch == branch)
    employees = query.order_by(Employee.is_active.desc(), Employee.name).all()
    departments = db.query(Department).order_by(Department.name).all()
    branches = db.query(Branch).order_by(Branch.name).all()
    active_branches = [b for b in branches if b.enabled]
    # Filter dropdown shows every branch (not just active) so employees on a
    # since-disabled branch are still findable -- same reasoning as the
    # ticket report's branch filter.
    filters = {"q": q, "department": department, "branch": branch}
    return dict(employees=employees, departments=departments,
                active_branches=active_branches, branches=branches, filters=filters)


@router.get("/employees", response_class=HTMLResponse)
def employees_page(request: Request, db: Session = Depends(get_db),
                   q: str | None = None, department: str | None = None,
                   branch: str | None = None, open_modal: str = ""):
    page_ctx = _employees_page_ctx(db, q=q, department=department, branch=branch)
    if open_modal:
        page_ctx["open_modal"] = open_modal
    return templates.TemplateResponse(
        "employees.html", ctx(request, db, **page_ctx),
    )


# --- settings (hub page with tabs) ----------------------------------------
def _settings_page_ctx(request: Request, db: Session, tab: str = "mode") -> dict:
    mode = assignment.get_assignment_mode(db)
    users = db.query(User).order_by(User.is_active.desc(), User.username).all()
    departments = db.query(Department).order_by(Department.name).all()
    branches = db.query(Branch).order_by(Branch.name).all()
    active_branches = [b for b in branches if b.enabled]
    antiviruses = db.query(Antivirus).order_by(Antivirus.name).all()
    asset_types = (
        db.query(AssetTypeOption)
        .order_by(AssetTypeOption.sort_order, AssetTypeOption.name).all()
    )
    topics = (db.query(TicketTopic)
              .order_by(TicketTopic.is_active.desc(),
                        TicketTopic.sort_order, TicketTopic.id).all())
    ticket_result_options = (
        db.query(TicketResultOption)
        .order_by(TicketResultOption.enabled.desc(),
                  TicketResultOption.sort_order, TicketResultOption.id).all()
    )
    valid_tabs = {"mode", "staff", "options", "topics", "system", "print_template"}
    session_role = request.session.get("role", "")
    if session_role == "supervisor":
        valid_tabs.add("purge")
        valid_tabs.add("ai")
        valid_tabs.add("endpoint")
    active_tab = tab if tab in valid_tabs else "mode"

    # Print Template Designer tab data -- NOT supervisor-gated (every admin
    # can manage this), so unlike purge_ctx/ai_ctx below this is computed
    # unconditionally rather than only for supervisors. Still only needed
    # once per page load regardless of active_tab, same Bootstrap
    # renders-every-pane reasoning as those two.
    print_templates_list = (
        db.query(PrintTemplate).order_by(PrintTemplate.is_active.desc(), PrintTemplate.name).all()
    )

    # System tab data: never expose secrets back to the page. Booleans show
    # the real current state; secret presence is just a flag.
    smtp_cfg = runtime_config.smtp_config(db)
    _brand_row = runtime_config.logo_row(db)  # singleton branding row (or None)
    system_ctx = {
        "telegram_token_set": bool(runtime_config.telegram_token(db)),
        "telegram_bot_username": runtime_config.telegram_bot_username(db),
        "telegram_bot_running": telegram_bot.is_running(),
        "smtp_host": smtp_cfg["host"],
        "smtp_port": smtp_cfg["port"],
        "smtp_user": smtp_cfg["user"],
        "smtp_password_set": bool(smtp_cfg["password"]),
        "smtp_from": smtp_cfg["from"],
        "smtp_use_tls": smtp_cfg["use_tls"],
        "smtp_use_ssl": smtp_cfg["use_ssl"],
        "app_url_value": runtime_config.app_url(db),
        "app_name_value": runtime_config.app_name(db),
        "brand_font": runtime_config.get_value(db, runtime_config.KEY_BRAND_FONT),
        "brand_effect": runtime_config.get_value(db, runtime_config.KEY_BRAND_EFFECT) or "none",
        "brand_color": runtime_config.get_value(db, runtime_config.KEY_BRAND_COLOR),
        "brand_color2": runtime_config.get_value(db, runtime_config.KEY_BRAND_COLOR2),
        "brand_size": runtime_config.get_value(db, runtime_config.KEY_BRAND_SIZE),
        "brand_bold": (runtime_config.get_value(db, runtime_config.KEY_BRAND_BOLD) or "").lower() in ("1", "true", "yes", "on"),
        "brand_underline": (runtime_config.get_value(db, runtime_config.KEY_BRAND_UNDERLINE) or "").lower() in ("1", "true", "yes", "on"),
        "brand_italic": (runtime_config.get_value(db, runtime_config.KEY_BRAND_ITALIC) or "").lower() in ("1", "true", "yes", "on"),
        "has_logo": bool(_brand_row and _brand_row.logo),
        "has_font": bool(_brand_row and _brand_row.font_file),
        "font_name": (_brand_row.font_name if _brand_row else None),
    }

    # Purge tab data (supervisor only). Bootstrap renders every tab-pane's
    # markup into the DOM regardless of which tab is active (just hidden via
    # CSS), so anything the purge-tab template references unguarded --
    # `full_reset_preview.employee_count` has no `if`/`or` fallback around
    # it -- must be in context on *every* tab, not just when active_tab ==
    # "purge", or it 500s on Jinja's UndefinedError the moment a supervisor
    # opens /settings on any other tab (the default landing tab included).
    purge_ctx: dict = {}
    if session_role == "supervisor":
        purge_ctx["full_reset_preview"] = _full_reset_preview(db)
    if active_tab == "purge" and session_role == "supervisor":
        today_d = date.today()
        purge_iatf_hint = date(today_d.year - 3, today_d.month, today_d.day)
        purge_scope = request.query_params.get("purge_scope", "all")
        purge_before = request.query_params.get("purge_before", "")
        purge_types = request.query_params.getlist("purge_type")
        purge_cats = request.query_params.getlist("purge_cat")
        auto_purge_raw = assignment.get_setting(db, "auto_purge_enabled", "0")
        auto_purge_enabled = auto_purge_raw == "1"
        cutoff, cutoff_valid = _purge_cutoff(purge_scope, purge_before or None)
        preview_data = (
            _selective_purge_preview(db, cutoff, purge_types, purge_cats)
            if (cutoff_valid and purge_types) else None
        )
        purge_ctx.update({
            "purge_scope": purge_scope,
            "purge_before": purge_before,
            "purge_types": purge_types,
            "purge_cats": purge_cats,
            "purge_iatf_hint": purge_iatf_hint,
            "purge_preview": preview_data,
            "auto_purge_enabled": auto_purge_enabled,
        })

    # AI Mode tab data (supervisor only) — same "compute on every tab, not
    # just when active" reasoning as purge_ctx above: Bootstrap renders all
    # tab-panes regardless of active_tab, so ai.html's variables must exist
    # even when a supervisor is looking at a different tab.
    ai_ctx: dict = {}
    if session_role == "supervisor":
        ai_cfg = runtime_config.ai_config(db)
        ai_ctx = {
            "ai_enabled": ai_cfg["enabled"],
            "ai_dialect_supported": runtime_config.ai_dialect_supported(db),
            "ai_provider": ai_cfg["provider"],
            "ai_gemini_key_set": bool(ai_cfg["gemini"]["key"]),
            "ai_gemini_embed_model": ai_cfg["gemini"]["embed_model"],
            "ai_gemini_chat_model": ai_cfg["gemini"]["chat_model"],
            "ai_openai_key_set": bool(ai_cfg["openai"]["key"]),
            "ai_openai_embed_model": ai_cfg["openai"]["embed_model"],
            "ai_openai_chat_model": ai_cfg["openai"]["chat_model"],
            "ai_knowledge_count": db.query(TicketKnowledge)
                .filter(TicketKnowledge.is_active == True).count(),
            "ai_ticket_knowledge_count": db.query(TicketKnowledge)
                .filter(TicketKnowledge.is_active == True,
                        TicketKnowledge.source == KnowledgeSource.TICKET).count(),
            "ai_import_batches": db.query(KnowledgeImportBatch)
                .order_by(KnowledgeImportBatch.created_at.desc()).limit(10).all(),
            "ai_feedback_bands": _ai_feedback_band_stats(db),
        }

    # Endpoint Control tab data (supervisor only) -- same "compute on every
    # tab, not just when active" reasoning as purge_ctx/ai_ctx above. Only
    # two genuine central concerns live here (see CLAUDE.md "Endpoint
    # Control" Phase 4): whether a block/install-activity event pings the
    # bell/Telegram, and how long a pulled log sticks around. Block rules
    # themselves are local-primary (each device's own dashboard) and the
    # device browser + per-device log-pull UI moved to its own page
    # (/endpoint-control) -- this tab just links out to that page.
    endpoint_ctx: dict = {}
    if session_role == "supervisor":
        endpoint_ctx = {
            "endpoint_notify_enabled": endpoint_control.notify_enabled(db),
            "endpoint_export_ttl_hours": endpoint_control.get_export_ttl_hours(db),
            "endpoint_api_key_set": bool(runtime_config.endpoint_api_token(db)),
            "endpoint_api_key_generated_at": runtime_config.endpoint_api_token_generated_at(db),
            "endpoint_api_key_generated_by": runtime_config.endpoint_api_token_generated_by(db),
        }

    return dict(
        assignment_mode=mode,
        ASSIGNMENT_MODES=AssignmentMode.ALL,
        users=users,
        departments=departments,
        branches=branches,
        active_branches=active_branches,
        antiviruses=antiviruses,
        asset_types=asset_types,
        topics=topics,
        ticket_result_options=ticket_result_options,
        ROLES=UserRole.SELECTABLE,
        staff_employee_options=_employees_for_picker(db),
        utc_now=datetime.utcnow(),
        system=system_ctx,
        MIN_PASSWORD_LENGTH=MIN_PASSWORD_LENGTH,
        active_tab=active_tab,
        current_user_id=request.session.get("user_id"),
        verifier_signature_user_id=runtime_config.verifier_signature_user_id(db),
        print_templates_list=print_templates_list,
        PAPER_SIZE_PRESETS=print_templates.PAPER_SIZE_PRESETS,
        **purge_ctx,
        **ai_ctx,
        **endpoint_ctx,
    )


@router.get("/settings", response_class=HTMLResponse)
def settings_page(
    request: Request,
    db: Session = Depends(get_db),
    tab: str = "mode",
    open_modal: str = "",
):
    page_ctx = _settings_page_ctx(request, db, tab)
    if open_modal:
        page_ctx["open_modal"] = open_modal
    return templates.TemplateResponse(
        "settings.html", ctx(request, db, **page_ctx),
    )


@router.post("/settings")
def settings_save(
    db: Session = Depends(get_db),
    assignment_mode: str = Form(...),
):
    if assignment_mode in AssignmentMode.ALL:
        assignment.set_setting(db, "assignment_mode", assignment_mode)
        db.commit()
    return flash("/settings?tab=mode", "บันทึกการตั้งค่าแล้ว")


def _settings_error(
    request: Request, db: Session, tab: str, *, open_modal: str,
    errors: dict | None = None, values: dict | None = None, warning: str | None = None,
) -> HTMLResponse:
    return form_error(request, db, "settings.html", _settings_page_ctx(request, db, tab),
                      open_modal=open_modal, errors=errors, values=values, warning=warning)


# === Endpoint Control (install blocking + on-demand activity-log pull) =====
# See CLAUDE.md "Endpoint Control". Business logic lives in
# endpoint_control.py, shared with the device-facing API in routers/endpoint.py.

@router.post("/settings/endpoint/notify")
def settings_endpoint_notify_save(
    request: Request,
    db: Session = Depends(get_db),
    notify_enabled: str = Form(default=""),
):
    """The one remaining org-wide switch for block/install-activity
    alerts -- block rules themselves are local-primary now (see
    CLAUDE.md "Endpoint Control" Phase 4), not editable from here."""
    require_supervisor(request, db)
    endpoint_control.set_notify_enabled(db, notify_enabled == "1")
    db.commit()
    return flash("/settings?tab=endpoint", "บันทึกการตั้งค่าแจ้งเตือนแล้ว")


@router.post("/settings/endpoint/export-ttl")
def settings_endpoint_export_ttl_save(
    request: Request,
    db: Session = Depends(get_db),
    ttl_hours: int = Form(...),
):
    require_supervisor(request, db)
    if ttl_hours < 1:
        return flash("/settings?tab=endpoint", "ระยะเวลาต้องมากกว่า 0 ชั่วโมง", "danger")
    endpoint_control.set_export_ttl_hours(db, ttl_hours)
    db.commit()
    return flash("/settings?tab=endpoint", "บันทึกระยะเวลาหมดอายุของไฟล์แล้ว")


@router.post("/settings/endpoint/api-key/generate")
def settings_endpoint_api_key_generate(request: Request, db: Session = Depends(get_db)):
    """"Generate Api Key" -- see runtime_config.KEY_ENDPOINT_API_TOKEN's own
    doc comment for why this is one shared value for every Endpoint Smart
    Guard install, not per-device: regenerating invalidates whatever was
    there before, everywhere, immediately (an org-wide kill switch if a
    device's key file ever leaks). The raw value is rendered directly into
    this one response only -- shown/downloadable exactly once, same "shown
    once, never retrievable again" convention as the web admin's own
    recovery code / TOTP setup secret -- and is never persisted anywhere
    except this DB row (which the auth checks compare against directly,
    same as the static .env token; not hashed, matching how that static
    token and other DB-stored secrets like the SMTP password already work
    in this app)."""
    require_supervisor(request, db)
    raw_token = secrets.token_urlsafe(32)
    runtime_config.set_value(db, runtime_config.KEY_ENDPOINT_API_TOKEN, raw_token)
    runtime_config.set_value(
        db, runtime_config.KEY_ENDPOINT_API_TOKEN_GENERATED_AT, datetime.utcnow().isoformat())
    runtime_config.set_value(
        db, runtime_config.KEY_ENDPOINT_API_TOKEN_GENERATED_BY, request.session.get("user") or "")
    db.commit()
    return templates.TemplateResponse(
        "settings.html",
        ctx(request, db, **_settings_page_ctx(request, db, "endpoint"),
            generated_api_key=raw_token,
            generated_api_key_server_url=runtime_config.app_url(db)),
    )


@router.post("/settings/endpoint/request-export")
async def settings_endpoint_request_export(
    request: Request,
    db: Session = Depends(get_db),
    asset_id: int = Form(...),
    date_from: str = Form(...),
    date_to: str = Form(...),
):
    """JS/`fetch`-driven, not a normal form POST -- see CLAUDE.md
    "Endpoint Control" Phase 3 UI/UX. A normal form submit would freeze
    the tab until the device replies (up to the client-side poll window
    below), so `endpoint_control_detail.html` fires this in the
    background and animates its own progress bar via the status route
    right after it, letting the admin navigate away immediately. Returns
    JSON, never a redirect.
    """
    me = require_supervisor(request, db)
    asset = db.get(Asset, asset_id)
    parsed_from, parsed_to = parse_date(date_from), parse_date(date_to)
    if not asset or not parsed_from or not parsed_to or parsed_from > parsed_to:
        return {"ok": False, "error": "ช่วงวันที่ไม่ถูกต้อง"}
    export = endpoint_control.request_log_export(db, asset.id, me.id, parsed_from, parsed_to)
    connected = endpoint_control.is_connected(asset.serial_number)
    if connected:
        # Fire-and-forget from this route's point of view -- the reply
        # (export_result) lands on the websocket handler independently of
        # this request, whenever it arrives; the admin's browser learns
        # about it by polling the status route below, not by this call
        # waiting on it.
        await endpoint_control.push_export_request(export, asset.serial_number)
    return {"ok": True, "exportId": export.id, "connected": connected}


@router.get("/settings/endpoint/export/{export_id}/status")
def settings_endpoint_export_status(export_id: int, request: Request, db: Session = Depends(get_db)):
    """Polled every ~1-2s by `endpoint_control_detail.html` while its
    progress bar is animating -- see the route above."""
    require_supervisor(request, db)
    export = db.get(EndpointLogExport, export_id)
    if not export:
        return {"status": "not_found"}
    return {"status": export.status, "error": export.error if export.status == EndpointLogExportStatus.FAILED else None}


@router.get("/settings/endpoint/export/{export_id}/download")
def settings_endpoint_export_download(
    export_id: int, request: Request, db: Session = Depends(get_db), back: str = "",
):
    require_supervisor(request, db)
    export = db.get(EndpointLogExport, export_id)
    if not export or export.status != EndpointLogExportStatus.DONE or not export.csv_data:
        return flash(back or "/settings?tab=endpoint", "ไฟล์นี้ยังไม่พร้อม หรือหมดอายุไปแล้ว", "danger")
    fname = f"endpoint-log-{export.asset_id}-{export.date_from}-{export.date_to}.csv"
    return Response(
        content=export.csv_data,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.get("/endpoint-control", response_class=HTMLResponse)
def endpoint_control_list(
    request: Request, db: Session = Depends(get_db),
    q: str | None = None, department: str | None = None, page: int = 1,
):
    """Device browser -- one card per synced machine (has a real
    serial_number), icon by asset_type, owner + online/offline at a
    glance. Click through to endpoint_control_detail for the actual
    management actions. Supervisor-only -- also enforced at the
    middleware level (see AuthGuardMiddleware.SUPERVISOR_PREFIXES).

    "Online" is a live check against the in-process websocket registry
    (endpoint_control.is_connected) -- see CLAUDE.md "Endpoint Control"
    Phase 3, redesigned -- not a last-poll timestamp, so this page needs
    no loading state of its own: a plain reload already reflects live
    status, which is why the template just has a "รีเฟรช" link rather than
    a progress indicator.

    q/department + pagination mirror /assets' own filter pattern --
    added once a fleet-scale org (500+ devices) made one flat, unfiltered
    grid impractical, see CLAUDE.md "Endpoint Control (/endpoint-control)
    filters for scale".
    """
    require_supervisor(request, db)
    query = db.query(Asset).filter(
        Asset.serial_number.isnot(None), Asset.serial_number != "",
    )
    if department or q:
        query = query.outerjoin(Employee, Asset.employee_id == Employee.id)
    if department:
        query = query.filter(Employee.department == department)
    if q:
        like = f"%{q}%"
        query = query.filter(or_(
            Asset.device_code.ilike(like),
            Asset.pc_name.ilike(like),
            Employee.name.ilike(like),
        ))
    assets, pagination = paginate(
        query.order_by(Asset.device_code, Asset.pc_name),
        page=page, per_page=24,
    )
    statuses = endpoint_control.device_statuses(db, [a.id for a in assets])
    devices = [
        {
            "asset": a,
            "online": endpoint_control.is_connected(a.serial_number),
            "last_seen_at": statuses[a.id].last_seen_at if a.id in statuses else None,
            "process_control_enabled": statuses[a.id].process_control_enabled if a.id in statuses else None,
        }
        for a in assets
    ]
    departments = [d.name for d in db.query(Department).order_by(Department.name).all()]
    filters = {"q": q, "department": department}
    return templates.TemplateResponse(
        "endpoint_control_list.html",
        ctx(request, db, devices=devices, departments=departments,
            filters=filters, pagination=pagination,
            page_query=build_query_string(filters)),
    )


@router.get("/endpoint-control/{asset_id}", response_class=HTMLResponse)
def endpoint_control_detail(asset_id: int, request: Request, db: Session = Depends(get_db)):
    require_supervisor(request, db)
    asset = db.get(Asset, asset_id)
    if not asset:
        return flash("/endpoint-control", "ไม่พบเครื่องนี้", "danger")
    status_row = endpoint_control.device_statuses(db, [asset_id]).get(asset_id)
    exports = (
        db.query(EndpointLogExport)
        .filter(EndpointLogExport.asset_id == asset_id)
        .order_by(EndpointLogExport.requested_at.desc())
        .limit(20).all()
    )
    alerts = endpoint_control.recent_alerts_for_asset(db, asset_id)
    return templates.TemplateResponse(
        "endpoint_control_detail.html",
        ctx(request, db, asset=asset,
            online=endpoint_control.is_connected(asset.serial_number),
            last_seen_at=status_row.last_seen_at if status_row else None,
            process_control_enabled=status_row.process_control_enabled if status_row else None,
            exports=exports, alerts=alerts,
            EndpointLogExportStatus=EndpointLogExportStatus),
    )


# === Employees (single source of truth for person-level data) ==============
# A row here is one human in the company. They own zero or more Assets and,
# once /start through the Telegram bot, get a telegram_chat_id so the bot
# can route ticket notifications. The PowerShell collector also resolves to
# rows in this table -- see legacy._resolve_employee().
_EMP_FLASH_URL = "/employees"


def _employees_list_url(filter_q: str, filter_department: str, filter_branch: str) -> str:
    """Rebuild the /employees list URL with whatever filter was active when
    the add/edit modal was opened, so saving doesn't dump the admin back to
    the unfiltered list mid-cleanup (e.g. filtering to one department and
    editing several rows in a row)."""
    params = {k: v for k, v in {
        "q": filter_q.strip(), "department": filter_department.strip(),
        "branch": filter_branch.strip(),
    }.items() if v}
    if not params:
        return _EMP_FLASH_URL
    return f"{_EMP_FLASH_URL}?{urllib.parse.urlencode(params)}"


@router.post("/employees/new")
def employees_new(
    request: Request, db: Session = Depends(get_db),
    first_name: str = Form(""),
    last_name: str = Form(""),
    department: str = Form(""),
    branch: str = Form(""),
    email: str = Form(""),
    phone: str = Form(""),
    telegram_chat_id: str = Form(""),
    confirm_duplicate: str = Form(""),
    filter_q: str = Form(""),
    filter_department: str = Form(""),
    filter_branch: str = Form(""),
):
    fn, ln = first_name.strip(), last_name.strip()
    name = f"{fn} {ln}".strip()
    values = dict(first_name=fn, last_name=ln, department=department, branch=branch,
                  email=email, phone=phone, telegram_chat_id=telegram_chat_id)
    tg = telegram_chat_id.strip() or None
    list_url = _employees_list_url(filter_q, filter_department, filter_branch)
    page_ctx = _employees_page_ctx(db, q=filter_q or None,
                                   department=filter_department or None,
                                   branch=filter_branch or None)
    errors: dict[str, str] = {}
    if not fn:
        errors["first_name"] = "ต้องใส่ชื่อ"
    if not ln:
        errors["last_name"] = "ต้องใส่นามสกุล"
    if not branch.strip():
        errors["branch"] = "ต้องเลือกสาขา"
    # Telegram ID stays a hard block (no confirm-anyway) -- it's the
    # identity key the bot/collector match employees by, so a duplicate
    # would make ticket routing ambiguous, unlike name/email. Surface
    # *which* employee already holds it (name + a link to their own edit
    # modal) -- a bare "already in use" with no way to find who is holding
    # it is a dead end for an admin who's sure no one else should have it
    # (often a stale/soft-closed row left over from an old machine).
    if tg:
        tg_clash = db.query(Employee).filter(Employee.telegram_chat_id == tg).first()
        if tg_clash:
            errors["telegram_chat_id"] = "Telegram ID นี้มีผู้ใช้งานแล้ว"
            values["tg_clash_id"] = tg_clash.id
            values["tg_clash_name"] = tg_clash.name
            values["tg_clash_active"] = tg_clash.is_active
    # Full name (first + last together) is a hard block, no confirm-anyway --
    # first name alone or last name alone can legitimately repeat (siblings/
    # relatives sharing a surname, unrelated people sharing a given name),
    # but the exact same full name is treated as the same physical person.
    # This closes the gap that let true duplicates through before:
    # Employee.telegram_chat_id is DB-unique but only when non-null, so two
    # rows with no Telegram ID set could otherwise both be created under an
    # identical name.
    name_clash = None
    if fn and ln:
        name_clash = db.query(Employee).filter(func.lower(Employee.name) == name.lower()).first()
        if name_clash:
            errors["first_name"] = (f"มีพนักงานชื่อ '{name}' อยู่แล้วในระบบ "
                                    f"({name_clash.department or 'ไม่ระบุแผนก'}) "
                                    f"— แก้ไขแถวเดิมแทนการเพิ่มใหม่")
    if errors:
        return form_error(request, db, "employees.html", page_ctx,
                          open_modal="newEmpModal", errors=errors, values=values)

    e = email.strip() or None

    # Email match still just warns-and-confirms (not a hard block) -- unlike
    # name, two different people can legitimately share a work email (e.g. a
    # shared department inbox).
    dup_msg = None
    if e and db.query(Employee).filter(func.lower(Employee.email) == e.lower()).first():
        dup_msg = f"อีเมล '{e}' มีพนักงานคนอื่นใช้อยู่แล้ว ต้องการเพิ่มพนักงานคนนี้ต่อหรือไม่?"
    if dup_msg and not confirm_duplicate:
        return form_error(request, db, "employees.html", page_ctx,
                          open_modal="newEmpModal", values=values, warning=dup_msg)

    db.add(Employee(
        name=name,
        department=department.strip() or None,
        branch=branch.strip() or None,
        email=e, phone=phone.strip() or None,
        telegram_chat_id=tg, is_active=True,
    ))
    db.commit()
    return flash(list_url, f"เพิ่มพนักงาน '{name}' แล้ว")


def _employees_edit_error(
    request: Request, db: Session, eid: int, redirect_url: str,
    *, errors: dict | None = None, values: dict | None = None, warning: str | None = None,
    filter_q: str = "", filter_department: str = "", filter_branch: str = "",
) -> HTMLResponse:
    """employees_edit's error-reopen dispatches to whichever of the 3 pages
    this edit modal can be posted from (see `redirect_url`, sourced from the
    form's `next` field) -- each needs its own full page context re-queried."""
    values = dict(values or {}, eid=eid)
    if redirect_url.startswith("/assets/inbox"):
        return form_error(request, db, "assets_inbox.html", _assets_inbox_ctx(db),
                          open_modal="editEmpModal", errors=errors, values=values, warning=warning)
    if redirect_url.startswith("/assets/"):
        tail = redirect_url.split("?", 1)[0].rsplit("/", 1)[-1]
        asset = db.get(Asset, int(tail)) if tail.isdigit() else None
        if asset:
            return form_error(request, db, "asset_detail.html", _asset_detail_ctx(db, asset),
                              open_modal="editEmpModal", errors=errors, values=values, warning=warning)
    page_ctx = _employees_page_ctx(db, q=filter_q or None,
                                   department=filter_department or None,
                                   branch=filter_branch or None)
    return form_error(request, db, "employees.html", page_ctx,
                      open_modal=f"editEmp-{eid}", errors=errors, values=values, warning=warning)


@router.post("/employees/{eid}/edit")
def employees_edit(
    eid: int, request: Request, db: Session = Depends(get_db),
    first_name: str = Form(""),
    last_name: str = Form(""),
    department: str = Form(""),
    branch: str = Form(""),
    email: str = Form(""),
    phone: str = Form(""),
    telegram_chat_id: str = Form(""),
    next: str = Form(""),
    confirm_duplicate: str = Form(""),
    filter_q: str = Form(""),
    filter_department: str = Form(""),
    filter_branch: str = Form(""),
):
    # `next` lets callers other than the Employees-tab modal (e.g. the
    # /assets/inbox or /assets/{id} pages) redirect back to their own
    # URL after a save. Whitelist to /assets/* and /settings to avoid
    # the form being abused as an open redirector.
    nxt = next.strip()
    if nxt and not (nxt.startswith("/assets") or nxt.startswith("/settings")):
        nxt = ""
    redirect_url = nxt or _employees_list_url(filter_q, filter_department, filter_branch)
    emp = db.get(Employee, eid)
    if not emp:
        return flash(redirect_url, "ไม่พบพนักงาน", "danger")

    fn, ln = first_name.strip(), last_name.strip()
    new_name = f"{fn} {ln}".strip()
    values = dict(first_name=fn, last_name=ln, department=department, branch=branch,
                  email=email, phone=phone, telegram_chat_id=telegram_chat_id, next=nxt)
    new_tg = telegram_chat_id.strip() or None
    edit_error_kwargs = dict(filter_q=filter_q, filter_department=filter_department,
                             filter_branch=filter_branch)
    errors: dict[str, str] = {}
    if not fn:
        errors["first_name"] = "ต้องใส่ชื่อ"
    if not ln:
        errors["last_name"] = "ต้องใส่นามสกุล"
    if not branch.strip():
        errors["branch"] = "ต้องเลือกสาขา"
    # Telegram ID stays a hard block (no confirm-anyway) -- see employees_new,
    # including the same "who's holding it, with a link" surfacing.
    if new_tg:
        tg_clash = (db.query(Employee)
                    .filter(Employee.telegram_chat_id == new_tg, Employee.id != emp.id)
                    .first())
        if tg_clash:
            errors["telegram_chat_id"] = "Telegram ID นี้มีผู้ใช้งานแล้ว"
            values["tg_clash_id"] = tg_clash.id
            values["tg_clash_name"] = tg_clash.name
            values["tg_clash_active"] = tg_clash.is_active
    # Full name is a hard block, no confirm-anyway -- see employees_new()
    # for why (first/last name alone can repeat, e.g. relatives sharing a
    # surname, but the exact full name is treated as the same person).
    if fn and ln:
        name_clash = (db.query(Employee)
                      .filter(func.lower(Employee.name) == new_name.lower(), Employee.id != emp.id)
                      .first())
        if name_clash:
            errors["first_name"] = (f"มีพนักงานชื่อ '{new_name}' อยู่แล้วในระบบ "
                                    f"({name_clash.department or 'ไม่ระบุแผนก'}) "
                                    f"— แก้ไขแถวเดิมแทนการเพิ่มใหม่")
    if errors:
        return _employees_edit_error(request, db, eid, redirect_url, errors=errors, values=values,
                                     **edit_error_kwargs)

    new_email = email.strip() or None

    # Email match still just warns-and-confirms -- see employees_new().
    dup_msg = None
    if new_email:
        clash = (db.query(Employee)
                 .filter(func.lower(Employee.email) == new_email.lower(),
                         Employee.id != emp.id).first())
        if clash:
            dup_msg = f"อีเมล '{new_email}' มีพนักงานคนอื่นใช้อยู่แล้ว ต้องการบันทึกต่อหรือไม่?"
    if dup_msg and not confirm_duplicate:
        return _employees_edit_error(request, db, eid, redirect_url, values=values, warning=dup_msg,
                                     **edit_error_kwargs)

    emp.name = new_name
    emp.department = department.strip() or None
    emp.branch = branch.strip() or None
    emp.email = new_email
    emp.phone = phone.strip() or None
    emp.telegram_chat_id = new_tg
    db.commit()
    return flash(redirect_url, f"บันทึกข้อมูล '{emp.name}' แล้ว")


@router.post("/employees/{eid}/toggle-active")
def employees_toggle_active(eid: int, db: Session = Depends(get_db)):
    emp = db.get(Employee, eid)
    if emp:
        emp.is_active = not emp.is_active
        db.commit()
    return flash(_EMP_FLASH_URL, "อัปเดตสถานะแล้ว")


@router.post("/employees/{eid}/delete")
def employees_delete(eid: int, db: Session = Depends(get_db)):
    emp = db.get(Employee, eid)
    if not emp:
        return flash(_EMP_FLASH_URL, "ไม่พบพนักงาน", "danger")
    # Still holding company equipment -- this isn't a real offboarding yet,
    # so don't touch personal data until the asset is transferred/released.
    if emp.assets:
        emp.is_active = False
        db.commit()
        return flash(_EMP_FLASH_URL,
                     f"ปิดบัญชี '{emp.name}' (ยังครอบครอง {len(emp.assets)} เครื่อง — โอนออกก่อนถึงจะลบข้อมูลได้)")
    # No assets left: fully erase this person's data (PDPA -- no legitimate
    # reason to keep a former employee's contact info / Telegram ID once
    # there's no active asset link). Ticket.employee_id FKs to this row, so
    # null it out first; the IATF audit trail is unaffected because
    # reporter_name/reporter_contact/department/branch are snapshotted onto
    # the Ticket itself at creation time, independent of the Employee row.
    db.query(Ticket).filter(Ticket.employee_id == eid).update(
        {"employee_id": None}, synchronize_session=False)
    name = emp.name
    db.delete(emp)
    db.commit()
    return flash(_EMP_FLASH_URL, f"ลบข้อมูล '{name}' แล้ว (ประวัติใบแจ้งซ่อมยังเก็บไว้)")


# === Employee bulk import (Settings → ทีมงาน) =============================
# Header aliases — admin downloads template with English headers but imports
# spreadsheets from HR that often use Thai. Accept both, case-insensitive.
_EMP_IMPORT_HEADERS = {
    "name":       ("name", "ชื่อ", "ชื่อ-นามสกุล", "ชื่อพนักงาน"),
    "email":      ("email", "อีเมล", "e-mail"),
    "department": ("department", "แผนก", "แผนก/ฝ่าย", "ฝ่าย"),
    "branch":     ("branch", "สาขา", "site"),
    "phone":      ("phone", "เบอร์", "เบอร์โทร", "โทร", "telephone"),
}


def _resolve_header(cell_value: str, headers_map: dict = _EMP_IMPORT_HEADERS) -> str | None:
    """Match a header cell to a canonical field name (or None if unknown)."""
    if not cell_value:
        return None
    norm = str(cell_value).strip().lower()
    for canonical, aliases in headers_map.items():
        if norm in aliases:
            return canonical
    return None


_EMPLOYEE_EXPORT_HEADERS = [
    "No.", "Name", "Department", "Branch", "Email", "Phone", "Telegram ID",
    "Active", "Asset Count", "Asset Device Codes",
]


@router.get("/employees/export.xlsx")
def employees_export(db: Session = Depends(get_db)):
    """Employee roster as xlsx, including which assets (if any) each person
    currently holds -- so the file alone shows who's assigned equipment and
    who isn't, without cross-referencing the assets export separately.
    """
    asset_map: dict[int, list[str]] = {}
    for employee_id, device_code in (
        db.query(Asset.employee_id, Asset.device_code)
        .filter(Asset.employee_id.isnot(None))
        .order_by(Asset.device_code)
        .all()
    ):
        asset_map.setdefault(employee_id, []).append(device_code or "-")

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Employees"
    ws.append(_EMPLOYEE_EXPORT_HEADERS)
    employees = db.query(Employee).order_by(Employee.department, Employee.name).all()
    for i, emp in enumerate(employees, start=1):
        codes = asset_map.get(emp.id, [])
        ws.append([_xlsx_safe(v) for v in [
            i, emp.name, emp.department or "", emp.branch or "",
            emp.email or "", emp.phone or "", emp.telegram_chat_id or "",
            "Active" if emp.is_active else "Inactive",
            len(codes), ", ".join(codes),
        ]])
    widths = [6, 26, 16, 12, 26, 16, 16, 10, 10, 40]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
    ws.freeze_panes = "A2"

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return Response(
        content=buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="employees_export.xlsx"'},
    )


@router.get("/employees/import/template.xlsx")
def employees_import_template():
    """Download an empty xlsx template with the expected column headers +
    one example row so HR sees the format at a glance."""
    from io import BytesIO
    from openpyxl import Workbook
    from fastapi.responses import StreamingResponse

    wb = Workbook()
    ws = wb.active
    ws.title = "Employees"
    ws.append(["name", "email", "department", "branch", "phone"])
    ws.append(["นายตัวอย่าง ใจดี", "example@bitsoft.app", "IT", "Fac.1", "081-234-5678"])
    # Reasonable column widths so admin can read what they pasted in
    for col, width in zip("ABCDE", (28, 32, 18, 14, 18)):
        ws.column_dimensions[col].width = width
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition":
                 'attachment; filename="employees_template.xlsx"'},
    )


@router.post("/employees/import")
async def employees_import(request: Request, db: Session = Depends(get_db)):
    """Bulk import / upsert from xlsx.

    Match by email (case-insensitive) — existing rows get **backfilled**
    (we never overwrite a non-empty value with a different one, so HR
    typos can't trash data already in the system). New rows are inserted.
    Returns a flash with a per-row summary.
    """
    from openpyxl import load_workbook
    form = await request.form()
    upload = form.get("file")
    if not upload or not hasattr(upload, "file"):
        return form_error(request, db, "employees.html", _employees_page_ctx(db),
                          open_modal="importEmpModal", errors={"file": "ไม่ได้แนบไฟล์"})
    try:
        wb = load_workbook(upload.file, read_only=True, data_only=True)
    except Exception as e:
        return form_error(request, db, "employees.html", _employees_page_ctx(db),
                          open_modal="importEmpModal", errors={"file": f"อ่านไฟล์ไม่ได้: {e}"})
    ws = wb.active

    # Header row → column index mapping. Tolerate extra cols (ignored).
    rows = ws.iter_rows(values_only=True)
    try:
        header_row = next(rows)
    except StopIteration:
        return form_error(request, db, "employees.html", _employees_page_ctx(db),
                          open_modal="importEmpModal", errors={"file": "ไฟล์ว่างเปล่า"})
    col_map: dict[str, int] = {}
    for idx, h in enumerate(header_row):
        canon = _resolve_header(h)
        if canon:
            col_map[canon] = idx
    if "name" not in col_map:
        return form_error(request, db, "employees.html", _employees_page_ctx(db),
                          open_modal="importEmpModal",
                          errors={"file": "ไม่พบคอลัมน์ 'name' — ดาวน์โหลด template ก่อน"})

    def cell(row, key):
        idx = col_map.get(key)
        if idx is None or idx >= len(row):
            return ""
        v = row[idx]
        return str(v).strip() if v is not None else ""

    created = 0
    updated = 0
    skipped: list[str] = []  # row 2 starts here (header was row 1)
    for line_no, row in enumerate(rows, start=2):
        if row is None or all(v in (None, "") for v in row):
            continue  # blank line — silently skip
        name = cell(row, "name")
        if not name:
            skipped.append(f"แถว {line_no}: ไม่มีชื่อ")
            continue
        email = cell(row, "email") or None
        dept  = cell(row, "department") or None
        branch = cell(row, "branch") or None
        phone = cell(row, "phone") or None

        existing = None
        if email:
            existing = (db.query(Employee)
                        .filter(func.lower(Employee.email) == email.lower())
                        .first())
        if existing:
            # Backfill missing fields only; never overwrite non-empty data
            changed = False
            if name and existing.name != name:
                # Update name even if non-empty — HR's spreadsheet is the
                # source of truth for the legal name spelling
                existing.name = name; changed = True
            for attr, val in (("department", dept), ("branch", branch),
                              ("phone", phone)):
                if val and not getattr(existing, attr):
                    setattr(existing, attr, val); changed = True
            if changed:
                updated += 1
            else:
                skipped.append(f"แถว {line_no}: '{name}' มีอยู่แล้ว ไม่มีอะไรเปลี่ยน")
        else:
            db.add(Employee(name=name, email=email, department=dept,
                            branch=branch, phone=phone, is_active=True))
            created += 1
    db.commit()

    parts = [f"นำเข้าเสร็จ: เพิ่ม {created} · อัปเดต {updated}"]
    if skipped:
        parts.append(f"ข้าม {len(skipped)}")
        # Cap detail at 5 lines to keep the flash readable
        for s in skipped[:5]:
            parts.append("· " + s)
        if len(skipped) > 5:
            parts.append(f"… และอีก {len(skipped) - 5} แถว")
    return flash(_EMP_FLASH_URL, " — ".join(parts),
                 "success" if (created or updated) else "warning")


# === Department + Branch admin (Settings → ตัวเลือก) =======================
_OPTIONS_FLASH_URL = "/settings?tab=options"


@router.post("/options/department/new")
def options_dept_new(request: Request, db: Session = Depends(get_db), name: str = Form("")):
    n = name.strip()
    if not n:
        return _settings_error(request, db, "options", open_modal="deptNewForm",
                               errors={"name": "ใส่ชื่อแผนกก่อน"}, values={"name": name})
    if db.query(Department).filter(func.lower(Department.name) == n.lower()).first():
        return _settings_error(request, db, "options", open_modal="deptNewForm",
                               errors={"name": f"มี '{n}' อยู่แล้ว"}, values={"name": name})
    db.add(Department(name=n))
    db.commit()
    return flash(_OPTIONS_FLASH_URL, f"เพิ่มแผนก '{n}' แล้ว")


@router.post("/options/department/{did}/edit")
def options_dept_edit(did: int, request: Request, name: str = Form(""),
                      code_prefix: str = Form(""), db: Session = Depends(get_db)):
    d = db.get(Department, did)
    if not d:
        return flash(_OPTIONS_FLASH_URL, "ไม่พบแผนกนี้", "danger")
    values = {"name": name, "code_prefix": code_prefix,
              "opt_type": "department", "opt_id": did, "opt_label": "แผนก"}
    new_name = name.strip()
    new_prefix = code_prefix.strip().upper() or None
    if not new_name:
        return _settings_error(request, db, "options", open_modal="renameOptionModal",
                               errors={"name": "ชื่อต้องไม่ว่าง"}, values=values)
    if new_prefix and not re.fullmatch(r"[A-Z0-9]{1,10}", new_prefix):
        return _settings_error(request, db, "options", open_modal="renameOptionModal",
                               errors={"code_prefix": "ใช้ได้เฉพาะตัวอักษร A-Z และตัวเลข ไม่เกิน 10 ตัว"},
                               values=values)
    if new_prefix and db.query(Department).filter(
            func.upper(Department.code_prefix) == new_prefix, Department.id != did).first():
        return _settings_error(request, db, "options", open_modal="renameOptionModal",
                               errors={"code_prefix": f"รหัสย่อ '{new_prefix}' มีแผนกอื่นใช้อยู่แล้ว"},
                               values=values)
    if new_name == d.name and new_prefix == d.code_prefix:
        return flash(_OPTIONS_FLASH_URL, "ไม่มีการเปลี่ยนแปลง", "warning")
    old_name = d.name
    d.name = new_name
    d.code_prefix = new_prefix
    affected = 0
    if new_name != old_name:
        affected = db.query(Employee).filter(Employee.department == old_name).update({"department": new_name})
    db.commit()
    msg = f"บันทึกแผนก '{new_name}' แล้ว"
    if affected:
        msg += f" (อัปเดตพนักงาน {affected} คน)"
    return flash(_OPTIONS_FLASH_URL, msg)


@router.post("/options/department/{did}/delete")
def options_dept_delete(did: int, db: Session = Depends(get_db)):
    d = db.get(Department, did)
    if not d:
        return flash(_OPTIONS_FLASH_URL, "ไม่พบแผนกนี้", "danger")
    in_use = db.query(func.count(Employee.id)).filter(Employee.department == d.name).scalar()
    if in_use:
        return flash(_OPTIONS_FLASH_URL, f"ลบไม่ได้ — มีพนักงาน {in_use} คนอยู่ในแผนกนี้", "danger")
    db.delete(d)
    db.commit()
    return flash(_OPTIONS_FLASH_URL, f"ลบแผนก '{d.name}' แล้ว")


@router.post("/options/branch/new")
def options_branch_new(request: Request, db: Session = Depends(get_db), name: str = Form("")):
    n = name.strip()
    if not n:
        return _settings_error(request, db, "options", open_modal="branchNewForm",
                               errors={"name": "ใส่ชื่อสาขาก่อน"}, values={"name": name})
    if db.query(func.count(Branch.id)).scalar() >= 20:
        return _settings_error(request, db, "options", open_modal="branchNewForm",
                               errors={"name": "เพิ่มสาขาได้สูงสุด 20 รายการ"}, values={"name": name})
    if db.query(Branch).filter(func.lower(Branch.name) == n.lower()).first():
        return _settings_error(request, db, "options", open_modal="branchNewForm",
                               errors={"name": f"มี '{n}' อยู่แล้ว"}, values={"name": name})
    db.add(Branch(name=n))
    db.commit()
    return flash(_OPTIONS_FLASH_URL, f"เพิ่มสาขา '{n}' แล้ว")


@router.post("/options/branch/{bid}/edit")
def options_branch_edit(bid: int, request: Request, name: str = Form(""), db: Session = Depends(get_db)):
    b = db.get(Branch, bid)
    if not b:
        return flash(_OPTIONS_FLASH_URL, "ไม่พบสาขานี้", "danger")
    values = {"name": name, "opt_type": "branch", "opt_id": bid, "opt_label": "สาขา"}
    new_name = name.strip()
    if not new_name:
        return _settings_error(request, db, "options", open_modal="renameOptionModal",
                               errors={"name": "ชื่อต้องไม่ว่าง"}, values=values)
    if new_name == b.name:
        return flash(_OPTIONS_FLASH_URL, "ไม่มีการเปลี่ยนแปลง", "warning")
    if db.query(Branch).filter(func.lower(Branch.name) == new_name.lower(), Branch.id != bid).first():
        return _settings_error(request, db, "options", open_modal="renameOptionModal",
                               errors={"name": f"มีสาขา '{new_name}' อยู่แล้ว"}, values=values)
    old_name = b.name
    b.name = new_name
    affected = db.query(Employee).filter(Employee.branch == old_name).update({"branch": new_name})
    db.commit()
    msg = f"เปลี่ยนชื่อสาขาเป็น '{new_name}' แล้ว"
    if affected:
        msg += f" (อัปเดตพนักงาน {affected} คน)"
    return flash(_OPTIONS_FLASH_URL, msg)


@router.post("/options/branch/{bid}/delete")
def options_branch_delete(bid: int, db: Session = Depends(get_db)):
    b = db.get(Branch, bid)
    if not b:
        return flash(_OPTIONS_FLASH_URL, "ไม่พบสาขานี้", "danger")
    in_use = db.query(func.count(Employee.id)).filter(Employee.branch == b.name).scalar()
    if in_use:
        return flash(_OPTIONS_FLASH_URL, f"ลบไม่ได้ — มีพนักงาน {in_use} คนอยู่ในสาขานี้", "danger")
    db.delete(b)
    db.commit()
    return flash(_OPTIONS_FLASH_URL, f"ลบสาขา '{b.name}' แล้ว")


@router.post("/options/branch/{bid}/toggle")
def options_branch_toggle(bid: int, db: Session = Depends(get_db)):
    b = db.get(Branch, bid)
    if not b:
        return flash(_OPTIONS_FLASH_URL, "ไม่พบสาขานี้", "danger")
    b.enabled = not b.enabled
    db.commit()
    state = "เปิดใช้งาน" if b.enabled else "ปิดใช้งาน"
    return flash(_OPTIONS_FLASH_URL, f"{state}สาขา '{b.name}' แล้ว")


@router.post("/options/antivirus/new")
def options_av_new(request: Request, db: Session = Depends(get_db), name: str = Form("")):
    n = name.strip()
    if not n:
        return _settings_error(request, db, "options", open_modal="avNewForm",
                               errors={"name": "ใส่ชื่อ Antivirus ก่อน"}, values={"name": name})
    if db.query(Antivirus).filter(func.lower(Antivirus.name) == n.lower()).first():
        return _settings_error(request, db, "options", open_modal="avNewForm",
                               errors={"name": f"มี '{n}' อยู่แล้ว"}, values={"name": name})
    db.add(Antivirus(name=n))
    db.commit()
    return flash(_OPTIONS_FLASH_URL, f"เพิ่ม Antivirus '{n}' แล้ว")


@router.post("/options/antivirus/{aid}/edit")
def options_av_edit(aid: int, request: Request, name: str = Form(""), db: Session = Depends(get_db)):
    av = db.get(Antivirus, aid)
    if not av:
        return flash(_OPTIONS_FLASH_URL, "ไม่พบ Antivirus นี้", "danger")
    values = {"name": name, "opt_type": "antivirus", "opt_id": aid, "opt_label": "Antivirus"}
    new_name = name.strip()
    if not new_name:
        return _settings_error(request, db, "options", open_modal="renameOptionModal",
                               errors={"name": "ชื่อต้องไม่ว่าง"}, values=values)
    if new_name == av.name:
        return flash(_OPTIONS_FLASH_URL, "ไม่มีการเปลี่ยนแปลง", "warning")
    if db.query(Antivirus).filter(func.lower(Antivirus.name) == new_name.lower(), Antivirus.id != aid).first():
        return _settings_error(request, db, "options", open_modal="renameOptionModal",
                               errors={"name": f"มี '{new_name}' อยู่แล้ว"}, values=values)
    old_name = av.name
    av.name = new_name
    affected = db.query(Asset).filter(Asset.antivirus == old_name).update({"antivirus": new_name})
    db.commit()
    msg = f"เปลี่ยนชื่อเป็น '{new_name}' แล้ว"
    if affected:
        msg += f" (อัปเดตเครื่อง {affected} เครื่อง)"
    return flash(_OPTIONS_FLASH_URL, msg)


@router.post("/options/antivirus/{aid}/delete")
def options_av_delete(aid: int, db: Session = Depends(get_db)):
    av = db.get(Antivirus, aid)
    if not av:
        return flash(_OPTIONS_FLASH_URL, "ไม่พบ Antivirus นี้", "danger")
    in_use = db.query(func.count(Asset.id)).filter(Asset.antivirus == av.name).scalar()
    if in_use:
        return flash(_OPTIONS_FLASH_URL, f"ลบไม่ได้ — มีเครื่อง {in_use} เครื่องใช้ Antivirus นี้อยู่", "danger")
    db.delete(av)
    db.commit()
    return flash(_OPTIONS_FLASH_URL, f"ลบ '{av.name}' แล้ว")


# === Asset type options (Settings → ตัวเลือก → ประเภทอุปกรณ์) ==============
# Replaces the old hardcoded AssetType.ALL tuple -- same soft-disable
# (`enabled`) pattern as Branch, plus an `is_system` guard (like
# TicketResultOption's seeded DONE row) protecting the seeded "Other" row,
# since asset_new_submit()'s empty-value fallback and legacy.py's collector
# fallback both depend on a row named "Other" always existing.
@router.post("/options/asset_type/new")
def options_asset_type_new(request: Request, db: Session = Depends(get_db), name: str = Form("")):
    n = name.strip()
    if not n:
        return _settings_error(request, db, "options", open_modal="assetTypeNewForm",
                               errors={"name": "ใส่ชื่อประเภทอุปกรณ์ก่อน"}, values={"name": name})
    if db.query(AssetTypeOption).filter(func.lower(AssetTypeOption.name) == n.lower()).first():
        return _settings_error(request, db, "options", open_modal="assetTypeNewForm",
                               errors={"name": f"มี '{n}' อยู่แล้ว"}, values={"name": name})
    db.add(AssetTypeOption(name=n))
    db.commit()
    return flash(_OPTIONS_FLASH_URL, f"เพิ่มประเภทอุปกรณ์ '{n}' แล้ว")


@router.post("/options/asset_type/{tid}/edit")
def options_asset_type_edit(tid: int, request: Request, name: str = Form(""), db: Session = Depends(get_db)):
    t = db.get(AssetTypeOption, tid)
    if not t:
        return flash(_OPTIONS_FLASH_URL, "ไม่พบประเภทอุปกรณ์นี้", "danger")
    values = {"name": name, "opt_type": "asset_type", "opt_id": tid, "opt_label": "ประเภทอุปกรณ์"}
    new_name = name.strip()
    if not new_name:
        return _settings_error(request, db, "options", open_modal="renameOptionModal",
                               errors={"name": "ชื่อต้องไม่ว่าง"}, values=values)
    if new_name == t.name:
        return flash(_OPTIONS_FLASH_URL, "ไม่มีการเปลี่ยนแปลง", "warning")
    if db.query(AssetTypeOption).filter(func.lower(AssetTypeOption.name) == new_name.lower(), AssetTypeOption.id != tid).first():
        return _settings_error(request, db, "options", open_modal="renameOptionModal",
                               errors={"name": f"มี '{new_name}' อยู่แล้ว"}, values=values)
    old_name = t.name
    t.name = new_name
    affected = db.query(Asset).filter(Asset.asset_type == old_name).update({"asset_type": new_name})
    db.commit()
    msg = f"เปลี่ยนชื่อประเภทอุปกรณ์เป็น '{new_name}' แล้ว"
    if affected:
        msg += f" (อัปเดตเครื่อง {affected} เครื่อง)"
    return flash(_OPTIONS_FLASH_URL, msg)


@router.post("/options/asset_type/{tid}/delete")
def options_asset_type_delete(tid: int, db: Session = Depends(get_db)):
    t = db.get(AssetTypeOption, tid)
    if not t:
        return flash(_OPTIONS_FLASH_URL, "ไม่พบประเภทอุปกรณ์นี้", "danger")
    if t.is_system:
        return flash(_OPTIONS_FLASH_URL, f"ลบ '{t.name}' ไม่ได้ — เป็นตัวเลือกหลักของระบบ", "danger")
    in_use = db.query(func.count(Asset.id)).filter(Asset.asset_type == t.name).scalar()
    if in_use:
        return flash(_OPTIONS_FLASH_URL, f"ลบไม่ได้ — มีเครื่อง {in_use} เครื่องเป็นประเภทนี้อยู่", "danger")
    db.delete(t)
    db.commit()
    return flash(_OPTIONS_FLASH_URL, f"ลบประเภทอุปกรณ์ '{t.name}' แล้ว")


@router.post("/options/asset_type/{tid}/toggle")
def options_asset_type_toggle(tid: int, db: Session = Depends(get_db)):
    t = db.get(AssetTypeOption, tid)
    if not t:
        return flash(_OPTIONS_FLASH_URL, "ไม่พบประเภทอุปกรณ์นี้", "danger")
    if t.is_system:
        return flash(_OPTIONS_FLASH_URL, f"'{t.name}' เป็นตัวเลือกหลักของระบบ ปิดใช้งานไม่ได้", "danger")
    t.enabled = not t.enabled
    db.commit()
    state = "เปิดใช้งาน" if t.enabled else "ปิดใช้งาน"
    return flash(_OPTIONS_FLASH_URL, f"{state}ประเภทอุปกรณ์ '{t.name}' แล้ว")


# === Ticket result options (Settings → ตัวเลือก → ผลการดำเนินการ) ==========
# Replaces the old hardcoded TicketResult class -- see CLAUDE.md's
# ticket-result redesign write-up. No hard-delete route: only Add / Edit /
# Toggle (enabled), same reasoning as TicketTopic's own soft-delete-when-
# in-use -- a `Ticket.result` value should never just vanish out from under
# historical tickets that already reference it. The 3 built-in rows
# (`is_system`) additionally can't be disabled at all (see the toggle route)
# since hiding "เสร็จสิ้น ปิดงาน" would leave no way to normally close a ticket.
# "บันทึกและปิดงาน" itself IS configurable per option again (reintroduced
# 2026-09-17, see CLAUDE.md "'บันทึกและปิดงาน' checkbox reintroduced" -- the
# 2026-09-02 removal is superseded) -- explicit user request to let an admin
# stop a non-final result (e.g. "รออะไหล่") from being used to close a ticket
# by accident. The one row this can never be turned off for is the seeded
# `TicketResult.DONE` option (`options_ticket_result_edit()` force-keeps it
# True, ignoring whatever the form submitted) -- that's what still guarantees
# every ticket always has at least one real way to close it.
# All 3 routes below are supervisor-only (2026-09-17, see CLAUDE.md "Ticket
# result option management is now Manager-only") -- these flags (especially
# `count_in_mttr`) directly control what counts toward IATF MTTR/downtime
# reporting, so letting any plain admin edit them was a real, unguarded
# path to quietly excluding tickets from those numbers.
def _ticket_result_option_flags(
    requires_root_cause: str, count_in_mttr: str, include_in_ai: str,
    allow_save: str, allow_save_and_close: str,
) -> dict:
    return {
        "requires_root_cause": bool(requires_root_cause),
        "count_in_mttr": bool(count_in_mttr),
        "include_in_ai": bool(include_in_ai),
        "allow_save": bool(allow_save),
        "allow_save_and_close": bool(allow_save_and_close),
    }


@router.post("/options/ticket-result/new")
def options_ticket_result_new(
    request: Request, db: Session = Depends(get_db),
    name: str = Form(""),
    requires_root_cause: str = Form(default=""),
    count_in_mttr: str = Form(default=""),
    include_in_ai: str = Form(default=""),
    allow_save: str = Form(default=""),
    allow_save_and_close: str = Form(default=""),
):
    require_supervisor(request, db)
    n = name.strip()
    if not n:
        return _settings_error(request, db, "options", open_modal="ticketResultNewModal",
                               errors={"name": "ใส่ชื่อผลการดำเนินการก่อน"}, values={"name": name})
    if db.query(TicketResultOption).filter(func.lower(TicketResultOption.name) == n.lower()).first():
        return _settings_error(request, db, "options", open_modal="ticketResultNewModal",
                               errors={"name": f"มี '{n}' อยู่แล้ว"}, values={"name": name})
    flags = _ticket_result_option_flags(
        requires_root_cause, count_in_mttr, include_in_ai, allow_save, allow_save_and_close)
    # A fresh, short, guaranteed-unique slug -- not derived from the Thai
    # name (no transliteration needed) since nothing outside this table
    # ever needs to read this value back out as human-readable text.
    value = f"custom_{secrets.token_hex(4)}"
    max_order = db.query(func.coalesce(func.max(TicketResultOption.sort_order), -1)).scalar()
    db.add(TicketResultOption(name=n, value=value, sort_order=max_order + 1, **flags))
    db.commit()
    return flash(_OPTIONS_FLASH_URL, f"เพิ่มผลการดำเนินการ '{n}' แล้ว")


@router.post("/options/ticket-result/{oid}/edit")
def options_ticket_result_edit(
    oid: int, request: Request, db: Session = Depends(get_db),
    name: str = Form(""),
    requires_root_cause: str = Form(default=""),
    count_in_mttr: str = Form(default=""),
    include_in_ai: str = Form(default=""),
    allow_save: str = Form(default=""),
    allow_save_and_close: str = Form(default=""),
):
    require_supervisor(request, db)
    opt = db.get(TicketResultOption, oid)
    if not opt:
        return flash(_OPTIONS_FLASH_URL, "ไม่พบผลการดำเนินการนี้", "danger")
    new_name = name.strip()
    if not new_name:
        return _settings_error(request, db, "options", open_modal=f"ticketResultEditModal-{oid}",
                               errors={"name": "ชื่อต้องไม่ว่าง"}, values={"name": name})
    if db.query(TicketResultOption).filter(
        func.lower(TicketResultOption.name) == new_name.lower(), TicketResultOption.id != oid,
    ).first():
        return _settings_error(request, db, "options", open_modal=f"ticketResultEditModal-{oid}",
                               errors={"name": f"มี '{new_name}' อยู่แล้ว"}, values={"name": name})
    flags = _ticket_result_option_flags(
        requires_root_cause, count_in_mttr, include_in_ai, allow_save, allow_save_and_close)
    if opt.is_system and opt.value == TicketResult.DONE:
        # The one option every install seeds as the normal "closed" path --
        # never let this be turned off, or an admin could accidentally leave
        # every ticket with no result at all that can close it.
        flags["allow_save_and_close"] = True
    opt.name = new_name
    for k, v in flags.items():
        setattr(opt, k, v)
    db.commit()
    return flash(_OPTIONS_FLASH_URL, f"แก้ไข '{new_name}' แล้ว")


@router.post("/options/ticket-result/{oid}/toggle")
def options_ticket_result_toggle(oid: int, request: Request, db: Session = Depends(get_db)):
    require_supervisor(request, db)
    opt = db.get(TicketResultOption, oid)
    if not opt:
        return flash(_OPTIONS_FLASH_URL, "ไม่พบผลการดำเนินการนี้", "danger")
    if opt.is_system and opt.enabled:
        return flash(_OPTIONS_FLASH_URL,
                     f"ปิดใช้งาน '{opt.name}' ไม่ได้ — เป็นตัวเลือกหลักของระบบ", "danger")
    opt.enabled = not opt.enabled
    db.commit()
    state = "เปิดใช้งาน" if opt.enabled else "ปิดใช้งาน"
    return flash(_OPTIONS_FLASH_URL, f"{state}'{opt.name}' แล้ว")


# === Ticket topics (Settings → หัวข้อแจ้งซ่อม) =============================
# Each topic carries default category + priority so the bot can create a
# fully-routed ticket from a single tap.
_TOPICS_FLASH_URL = "/settings?tab=topics"


@router.post("/topics/new")
def topics_new(
    request: Request,
    db: Session = Depends(get_db),
    name: str = Form(""),
    category: str = Form(TicketCategory.OTHER),
    priority: str = Form(Priority.NORMAL),
    description: str = Form(""),
):
    values = dict(name=name, category=category, priority=priority, description=description)
    n = name.strip()
    if not n:
        return _settings_error(request, db, "topics", open_modal="newTopicModal",
                               errors={"name": "ต้องใส่ชื่อหัวข้อ"}, values=values)
    if db.query(TicketTopic).filter(func.lower(TicketTopic.name) == n.lower()).first():
        return _settings_error(request, db, "topics", open_modal="newTopicModal",
                               errors={"name": f"มี '{n}' อยู่แล้ว"}, values=values)
    cat = category if category in TicketCategory.ALL else TicketCategory.OTHER
    prio = priority if priority in Priority.ALL else Priority.NORMAL
    # Append to the bottom of the picker by default
    max_order = db.query(func.max(TicketTopic.sort_order)).scalar() or 0
    db.add(TicketTopic(
        name=n, category=cat, priority=prio,
        description=description.strip() or None,
        sort_order=max_order + 1, is_active=True,
    ))
    db.commit()
    return flash(_TOPICS_FLASH_URL, f"เพิ่มหัวข้อ '{n}' แล้ว")


@router.post("/topics/{tid}/edit")
def topics_edit(
    tid: int, request: Request, db: Session = Depends(get_db),
    name: str = Form(""),
    category: str = Form(TicketCategory.OTHER),
    priority: str = Form(Priority.NORMAL),
    description: str = Form(""),
):
    t = db.get(TicketTopic, tid)
    if not t:
        return flash(_TOPICS_FLASH_URL, "ไม่พบหัวข้อ", "danger")
    values = dict(name=name, category=category, priority=priority, description=description)
    n = name.strip()
    if not n:
        return _settings_error(request, db, "topics", open_modal=f"editTopicModal{tid}",
                               errors={"name": "ต้องใส่ชื่อหัวข้อ"}, values=values)
    clash = (db.query(TicketTopic)
             .filter(func.lower(TicketTopic.name) == n.lower(),
                     TicketTopic.id != tid).first())
    if clash:
        return _settings_error(request, db, "topics", open_modal=f"editTopicModal{tid}",
                               errors={"name": f"มี '{n}' อยู่แล้ว"}, values=values)
    t.name = n
    if category in TicketCategory.ALL:
        t.category = category
    if priority in Priority.ALL:
        t.priority = priority
    t.description = description.strip() or None
    db.commit()
    return flash(_TOPICS_FLASH_URL, "บันทึกแล้ว")


@router.post("/topics/{tid}/toggle")
def topics_toggle(tid: int, db: Session = Depends(get_db)):
    t = db.get(TicketTopic, tid)
    if t:
        t.is_active = not t.is_active
        db.commit()
    return flash(_TOPICS_FLASH_URL, "อัปเดตแล้ว")


@router.post("/topics/{tid}/delete")
def topics_delete(tid: int, db: Session = Depends(get_db)):
    t = db.get(TicketTopic, tid)
    if not t:
        return flash(_TOPICS_FLASH_URL, "ไม่พบหัวข้อ", "danger")
    # If the topic has been used we soft-delete (deactivate) to keep
    # historical tickets readable.
    used = (db.query(Ticket).filter(Ticket.topic_id == tid).limit(1).first())
    if used:
        t.is_active = False
        msg = f"ปิดใช้งาน '{t.name}' (เคยถูกใช้แล้ว — เก็บไว้เพื่อประวัติ)"
    else:
        db.delete(t)
        msg = f"ลบ '{t.name}' แล้ว"
    db.commit()
    return flash(_TOPICS_FLASH_URL, msg)


# === Consumables (mice, keyboards, ...) ====================================
def _consumables_page_ctx(db: Session, category: str | None = None,
                          q: str | None = None, low: str | None = None) -> dict:
    query = db.query(Consumable)
    if category:
        query = query.filter(Consumable.category == category)
    if q:
        like = f"%{q}%"
        query = query.filter(or_(
            Consumable.name.ilike(like),
            Consumable.brand.ilike(like),
            Consumable.model.ilike(like),
        ))
    if low == "1":
        query = query.filter(Consumable.stock_qty <= Consumable.low_stock_threshold)
    items = query.order_by(Consumable.category, Consumable.name).all()

    # Per-user totals across the whole inventory (for the right-side panel)
    by_user = (
        db.query(ConsumableIssue.issued_to, func.sum(ConsumableIssue.qty))
        .group_by(ConsumableIssue.issued_to)
        .order_by(func.sum(ConsumableIssue.qty).desc())
        .limit(20)
        .all()
    )

    # Name/brand/model/unit autocomplete on the "new item" form is now live
    # search-as-you-type against GET /api/consumables/field-suggest (see
    # that route's own doc comment) -- no preloaded option list needed here
    # anymore, migrated 2026-09-25 off the old full-SELECT-DISTINCT version.
    return dict(items=items, by_user=by_user,
                CATEGORIES=ConsumableCategory.ALL,
                filters={"category": category, "q": q, "low": low})


def _consumables_list_url(filter_category: str, filter_q: str, filter_low: str) -> str:
    """Rebuild the /consumables list URL with whatever filter was active when
    an action (เบิก/เพิ่มสต็อก/ลบ/เพิ่มรายการ) was triggered, so saving doesn't
    dump the admin back to the unfiltered list -- same convention as
    _employees_list_url."""
    params = {k: v for k, v in {
        "category": filter_category.strip(), "q": filter_q.strip(), "low": filter_low.strip(),
    }.items() if v}
    if not params:
        return "/consumables"
    return f"/consumables?{urllib.parse.urlencode(params)}"


@router.get("/consumables", response_class=HTMLResponse)
def consumables_list(request: Request, db: Session = Depends(get_db),
                     category: str | None = None, q: str | None = None,
                     low: str | None = None):
    return templates.TemplateResponse(
        "consumables.html",
        ctx(request, db, **_consumables_page_ctx(db, category, q, low)),
    )


@router.get("/consumables/export.xlsx")
def consumables_export(db: Session = Depends(get_db)):
    """Current inventory as xlsx — same columns as the import template, so
    an exported file can be edited and re-imported directly.

    Must stay registered before `/consumables/{cid}` -- Starlette matches
    routes in registration order, and `{cid}: int` would otherwise catch
    "export.xlsx" first and fail its int conversion with a 422.
    """
    from io import BytesIO
    from fastapi.responses import StreamingResponse

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Consumables"
    ws.append(_CONSUMABLE_EXPORT_HEADERS)
    for it in db.query(Consumable).order_by(Consumable.category, Consumable.name).all():
        ws.append([_xlsx_safe(v) for v in [
            it.name, it.category, it.brand or "", it.model or "",
            it.unit, it.stock_qty, it.low_stock_threshold,
        ]])
    for col, width in zip("ABCDEFG", (28, 14, 16, 18, 10, 12, 18)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A2"
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition":
                 'attachment; filename="consumables_export.xlsx"'},
    )


@router.get("/consumables/{cid}", response_class=HTMLResponse)
def consumable_detail(cid: int, request: Request, db: Session = Depends(get_db)):
    item = db.get(Consumable, cid)
    if not item:
        return RedirectResponse("/consumables?msg=ไม่พบรายการ&kind=danger", status_code=303)
    issues = (
        db.query(ConsumableIssue)
        .filter(ConsumableIssue.consumable_id == cid)
        .order_by(ConsumableIssue.issued_at.desc())
        .all()
    )
    return templates.TemplateResponse(
        "consumable_detail.html",
        ctx(request, db, item=item, issues=issues),
    )


@router.post("/consumables/new")
def consumables_new(
    request: Request, db: Session = Depends(get_db),
    name: str = Form(""),
    category: str = Form(ConsumableCategory.OTHER),
    brand: str = Form(""), model: str = Form(""),
    unit: str = Form("ชิ้น"),
    stock_qty: int = Form(0),
    low_stock_threshold: int = Form(5),
    filter_category: str = Form(""),
    filter_q: str = Form(""),
    filter_low: str = Form(""),
):
    values = dict(name=name, category=category, brand=brand, model=model, unit=unit,
                  stock_qty=stock_qty, low_stock_threshold=low_stock_threshold)
    list_url = _consumables_list_url(filter_category, filter_q, filter_low)
    page_ctx = _consumables_page_ctx(db, category=filter_category or None,
                                     q=filter_q or None, low=filter_low or None)
    if not name.strip():
        return form_error(request, db, "consumables.html", page_ctx,
                          open_modal="newItemModal",
                          errors={"name": "ต้องมีชื่อรายการ"}, values=values)
    if category not in ConsumableCategory.ALL:
        category = ConsumableCategory.OTHER
    db.add(Consumable(
        name=name.strip(),
        category=category,
        brand=brand.strip() or None,
        model=model.strip() or None,
        unit=unit.strip() or "ชิ้น",
        stock_qty=max(0, stock_qty),
        low_stock_threshold=max(0, low_stock_threshold),
    ))
    db.commit()
    return flash(list_url, f"เพิ่ม '{name}' แล้ว")


@router.post("/consumables/{cid}/issue")
def consumables_issue(
    cid: int, request: Request, db: Session = Depends(get_db),
    issued_to: str = Form(""),
    department: str = Form(""),
    qty: int = Form(1),
    note: str = Form(""),
    filter_category: str = Form(""),
    filter_q: str = Form(""),
    filter_low: str = Form(""),
):
    list_url = _consumables_list_url(filter_category, filter_q, filter_low)
    item = db.get(Consumable, cid)
    if not item:
        return flash(list_url, "ไม่พบรายการ", "danger")
    values = dict(issued_to=issued_to, department=department, qty=qty, note=note)
    page_ctx = _consumables_page_ctx(db, category=filter_category or None,
                                     q=filter_q or None, low=filter_low or None)
    to = issued_to.strip()
    if not to:
        return form_error(request, db, "consumables.html", page_ctx,
                          open_modal=f"issueModal-{cid}",
                          errors={"issued_to": "ต้องระบุผู้รับ"}, values=values)
    q = max(1, qty)
    if item.stock_qty < q:
        return form_error(request, db, "consumables.html", page_ctx,
                          open_modal=f"issueModal-{cid}",
                          errors={"qty": f"สต็อกไม่พอ (เหลือ {item.stock_qty} {item.unit})"},
                          values=values)
    item.stock_qty -= q
    db.add(ConsumableIssue(
        consumable_id=item.id,
        issued_to=to,
        department=department.strip() or None,
        qty=q,
        note=note.strip() or None,
        issued_by=request.session.get("user", "web"),
    ))
    db.commit()
    return flash(list_url, f"เบิก '{item.name}' × {q} ให้ {to} แล้ว")


@router.post("/consumables/{cid}/restock")
def consumables_restock(
    cid: int, db: Session = Depends(get_db),
    qty: int = Form(...),
    filter_category: str = Form(""),
    filter_q: str = Form(""),
    filter_low: str = Form(""),
):
    list_url = _consumables_list_url(filter_category, filter_q, filter_low)
    item = db.get(Consumable, cid)
    if not item:
        return flash(list_url, "ไม่พบรายการ", "danger")
    q = max(1, qty)
    item.stock_qty += q
    db.commit()
    return flash(list_url, f"เพิ่มสต็อก '{item.name}' อีก {q} {item.unit}")


@router.post("/consumables/{cid}/delete")
def consumables_delete(
    cid: int, db: Session = Depends(get_db),
    filter_category: str = Form(""),
    filter_q: str = Form(""),
    filter_low: str = Form(""),
):
    list_url = _consumables_list_url(filter_category, filter_q, filter_low)
    item = db.get(Consumable, cid)
    if item:
        db.delete(item)
        db.commit()
    return flash(list_url, "ลบรายการแล้ว")


# === Consumables bulk import / export ======================================
_CONSUMABLE_IMPORT_HEADERS = {
    "name":                ("name", "ชื่อ", "ชื่อรายการ"),
    "category":            ("category", "หมวด", "ประเภท"),
    "brand":               ("brand", "ยี่ห้อ"),
    "model":               ("model", "รุ่น"),
    "unit":                ("unit", "หน่วย"),
    "stock_qty":           ("stock_qty", "stock", "สต็อก", "สต็อกตั้งต้น", "จำนวน"),
    "low_stock_threshold": ("low_stock_threshold", "threshold", "เกณฑ์เตือน", "เกณฑ์เตือนใกล้หมด"),
}
_CONSUMABLE_EXPORT_HEADERS = [
    "name", "category", "brand", "model", "unit", "stock_qty", "low_stock_threshold",
]


@router.get("/consumables/import/template.xlsx")
def consumables_import_template():
    """Empty xlsx template with the expected columns + one example row."""
    from io import BytesIO
    from openpyxl import Workbook
    from fastapi.responses import StreamingResponse

    wb = Workbook()
    ws = wb.active
    ws.title = "Consumables"
    ws.append(_CONSUMABLE_EXPORT_HEADERS)
    ws.append(["เมาส์ Logitech", ConsumableCategory.MOUSE, "Logitech", "M185", "ชิ้น", 10, 5])
    for col, width in zip("ABCDEFG", (28, 14, 16, 18, 10, 12, 18)):
        ws.column_dimensions[col].width = width
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition":
                 'attachment; filename="consumables_template.xlsx"'},
    )


@router.post("/consumables/import")
async def consumables_import(request: Request, db: Session = Depends(get_db)):
    """Bulk-create from xlsx. Matches existing rows by name+brand+model
    (case-insensitive) and skips them untouched -- re-importing a file never
    silently changes stock counts that are already tracked in the system."""
    from openpyxl import load_workbook
    form = await request.form()
    upload = form.get("file")
    if not upload or not hasattr(upload, "file"):
        return form_error(request, db, "consumables.html", _consumables_page_ctx(db),
                          open_modal="importItemModal", errors={"file": "ไม่ได้แนบไฟล์"})
    try:
        wb = load_workbook(upload.file, read_only=True, data_only=True)
    except Exception as e:
        return form_error(request, db, "consumables.html", _consumables_page_ctx(db),
                          open_modal="importItemModal", errors={"file": f"อ่านไฟล์ไม่ได้: {e}"})
    ws = wb.active

    rows = ws.iter_rows(values_only=True)
    try:
        header_row = next(rows)
    except StopIteration:
        return form_error(request, db, "consumables.html", _consumables_page_ctx(db),
                          open_modal="importItemModal", errors={"file": "ไฟล์ว่างเปล่า"})
    col_map: dict[str, int] = {}
    for idx, h in enumerate(header_row):
        canon = _resolve_header(h, _CONSUMABLE_IMPORT_HEADERS)
        if canon:
            col_map[canon] = idx
    if "name" not in col_map:
        return form_error(request, db, "consumables.html", _consumables_page_ctx(db),
                          open_modal="importItemModal",
                          errors={"file": "ไม่พบคอลัมน์ 'name' — ดาวน์โหลด template ก่อน"})

    def cell(row, key):
        idx = col_map.get(key)
        if idx is None or idx >= len(row):
            return ""
        v = row[idx]
        return str(v).strip() if v is not None else ""

    def cell_int(row, key, default):
        raw = cell(row, key)
        try:
            return max(0, int(float(raw)))
        except ValueError:
            return default

    existing_keys = {
        (c.name.lower(), (c.brand or "").lower(), (c.model or "").lower())
        for c in db.query(Consumable).all()
    }

    created = 0
    skipped: list[str] = []
    for line_no, row in enumerate(rows, start=2):
        if row is None or all(v in (None, "") for v in row):
            continue
        name = cell(row, "name")
        if not name:
            skipped.append(f"แถว {line_no}: ไม่มีชื่อรายการ")
            continue
        brand = cell(row, "brand") or None
        model = cell(row, "model") or None
        key = (name.lower(), (brand or "").lower(), (model or "").lower())
        if key in existing_keys:
            skipped.append(f"แถว {line_no}: '{name}' มีอยู่แล้ว")
            continue
        category = cell(row, "category") or ConsumableCategory.OTHER
        if category not in ConsumableCategory.ALL:
            category = ConsumableCategory.OTHER
        unit = cell(row, "unit") or "ชิ้น"
        db.add(Consumable(
            name=name, category=category, brand=brand, model=model, unit=unit,
            stock_qty=cell_int(row, "stock_qty", 0),
            low_stock_threshold=cell_int(row, "low_stock_threshold", 5),
        ))
        existing_keys.add(key)
        created += 1
    db.commit()

    parts = [f"นำเข้าเสร็จ: เพิ่ม {created} รายการ"]
    if skipped:
        parts.append(f"ข้าม {len(skipped)}")
        for s in skipped[:5]:
            parts.append("· " + s)
        if len(skipped) > 5:
            parts.append(f"… และอีก {len(skipped) - 5} แถว")
    return flash("/consumables", " — ".join(parts),
                 "success" if created else "warning")
