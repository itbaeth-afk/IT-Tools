"""Endpoint install-blocking + activity-log-pull feature.

Ported from the (never-networked) BrokenHart prototype's process-control
service — see CLAUDE.md "Endpoint Control". This module holds the plain
business logic; it's imported by both `routers/endpoint.py` (the
device-facing JSON API the Windows service polls/posts to) and
`routers/web.py` (the supervisor-only Settings tab + log-pull UI). Keeping
it here, rather than in either router, mirrors how `assignment.py` is
shared between `legacy.py` and `web.py`.

Three data tiers, deliberately not one:
  1. Asset/AV/owner data -- unchanged, still goes through `/exec`.
  2. Alerts (blocked installs) -- small, sent immediately, permanent, via
     the existing Notification/web_notify infra, manager-only.
  3. Detailed activity logs -- pulled on demand only. Every pull fetches
     the full requested range fresh from the device (never incremental),
     assembled into a CSV stored as a DB blob with an expiry -- never a
     file on the app container's disk, which has no persistent volume and
     is wiped on every `docker compose up -d --build app`.
"""
import json
import re
from datetime import date, datetime, timedelta

from sqlalchemy.orm import Session

from . import runtime_config
from .assignment import web_notify
from .models import (
    Asset,
    EndpointDeviceStatus,
    EndpointLogExport,
    EndpointLogExportStatus,
    Notification,
    User,
    UserRole,
    WebNotificationKind,
)

# A device is "online" if its service polled within this window. Purely a
# display heuristic (see EndpointDeviceStatus) -- no alert or enforcement
# logic depends on it.
ONLINE_THRESHOLD = timedelta(minutes=5)

KEY_RULES = "endpoint_block_rules"
KEY_EXPORT_TTL_HOURS = "endpoint_export_ttl_hours"
DEFAULT_EXPORT_TTL_HOURS = 48

# Same defaults BrokenHart's prototype shipped with (see its CLAUDE.md
# "Process Control subsystem") -- an admin edits these from the Settings
# tab, this is just what a fresh install starts from.
DEFAULT_RULES = {
    "enabled": False,  # off by default -- pilot machines opt in explicitly
    # Whether a block fires a Manager notification at all -- independent
    # of "enabled" above (that's enforcement; this is alerting). Defaults
    # True since a Manager turning enforcement on almost certainly wants
    # to hear about it too, but the two are separate on/off switches.
    "notifyEnabled": True,
    "blockedExtensions": [".exe", ".msi"],
    "trustedFolders": [r"C:\Program Files", r"C:\Program Files (x86)", r"C:\Windows"],
    "blockedFilenames": [],
    "commandPatterns": [
        "raw.githubusercontent.com", "iex ", "-enc ",
        "mshta", "regsvr32 /i:http", "rundll32.exe javascript:", "wscript.shell",
        "vssadmin delete shadows", "wmic process call create", "schtasks /create",
        r"reg add hkcu\software\microsoft\windows\currentversion\run",
        "add-mppreference -exclusionpath", "set-mppreference -disablerealtimemonitoring",
        "psexec",
    ],
}

# Strips characters invalid in XML 1.0 / liable to break a CSV viewer --
# same lesson as `web.py`'s `_xlsx_safe()`: a stray control byte in
# WMI-sourced text (window titles, process paths) 500'd an entire export
# once already. Defined locally rather than importing web.py's private
# helper, to keep this module's only dependency direction into web.py at
# zero (web.py imports this module, not the other way around).
_ILLEGAL_CHARACTERS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _csv_safe(value: str) -> str:
    return _ILLEGAL_CHARACTERS_RE.sub("", value) if isinstance(value, str) else value


# === block-rule config (Setting key/value, no new table) ===================

def get_rules(db: Session) -> dict:
    raw = runtime_config.get_value(db, KEY_RULES, "")
    if not raw:
        return dict(DEFAULT_RULES)
    try:
        rules = json.loads(raw)
    except ValueError:
        return dict(DEFAULT_RULES)
    return {**DEFAULT_RULES, **rules}


def set_rules(db: Session, rules: dict) -> None:
    runtime_config.set_value(db, KEY_RULES, json.dumps(rules))


def get_export_ttl_hours(db: Session) -> int:
    raw = runtime_config.get_value(db, KEY_EXPORT_TTL_HOURS, "")
    try:
        return int(raw) if raw else DEFAULT_EXPORT_TTL_HOURS
    except ValueError:
        return DEFAULT_EXPORT_TTL_HOURS


def set_export_ttl_hours(db: Session, hours: int) -> None:
    runtime_config.set_value(db, KEY_EXPORT_TTL_HOURS, str(hours))


# === alerts (tier 2) =========================================================

def fire_block_alert(db: Session, asset: Asset, process_name: str,
                      path: str | None, reason: str) -> None:
    """A blocked-install event just happened on `asset`. Notify every
    Manager (supervisor role) immediately -- manager-only visibility was
    an explicit decision, not every admin gets this. Reuses the existing
    web bell (+ Telegram mirror if that recipient's own "รับแจ้งเตือน
    Telegram" toggle is on -- web_notify()'s existing per-user mirror,
    not a separate code path here), same as every other web_notify() call
    site in this app.

    No-ops entirely if the org-wide "notifyEnabled" rule is off -- that's
    a deliberate separate switch from enforcement (`rules["enabled"]"),
    not something to fold into one flag.
    """
    if not get_rules(db).get("notifyEnabled", True):
        return
    who = (asset.employee.name if asset.employee else None) or asset.pc_name or asset.device_code or f"#{asset.id}"
    title = f"บล็อกการติดตั้งโปรแกรม: {who}"
    body = f"{process_name}" + (f" ({path})" if path else "") + f" — เหตุผล: {reason}"
    link = f"/assets/{asset.id}"
    supervisor_ids = [
        row[0] for row in
        db.query(User.id).filter(User.role == UserRole.SUPERVISOR, User.is_active.is_(True)).all()
    ]
    for uid in supervisor_ids:
        web_notify(db, uid, WebNotificationKind.ENDPOINT_BLOCKED, title, body=body, link=link)


def recent_alerts_for_asset(db: Session, asset_id: int, limit: int = 20) -> list[Notification]:
    """Every supervisor gets their own Notification row per block event
    (see fire_block_alert), so a raw query would show the same event
    once per Manager account. Dedup by (title, body) in Python -- simpler
    and more portable across SQLite/Postgres/MySQL than a DISTINCT with an
    ORDER BY column outside the SELECT list.
    """
    rows = (
        db.query(Notification)
        .filter(Notification.link == f"/assets/{asset_id}",
                Notification.kind == WebNotificationKind.ENDPOINT_BLOCKED)
        .order_by(Notification.created_at.desc())
        .limit(200)
        .all()
    )
    seen: set[tuple[str, str | None]] = set()
    out: list[Notification] = []
    for row in rows:
        key = (row.title, row.body)
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
        if len(out) >= limit:
            break
    return out


# === online/offline (best effort) ===========================================

def touch_device_status(db: Session, asset_id: int) -> None:
    """Called every time a device's poll reaches /api/endpoint/rules --
    the only signal the server has that it's alive. Caller commits."""
    row = db.get(EndpointDeviceStatus, asset_id)
    if row:
        row.last_seen_at = datetime.utcnow()
    else:
        db.add(EndpointDeviceStatus(asset_id=asset_id, last_seen_at=datetime.utcnow()))


def is_online(last_seen_at: datetime | None) -> bool:
    return bool(last_seen_at and datetime.utcnow() - last_seen_at < ONLINE_THRESHOLD)


def device_statuses(db: Session, asset_ids: list[int]) -> dict[int, datetime | None]:
    """Bulk last_seen_at lookup for a device-list page -- one query
    instead of N+1 per asset."""
    if not asset_ids:
        return {}
    rows = (
        db.query(EndpointDeviceStatus)
        .filter(EndpointDeviceStatus.asset_id.in_(asset_ids))
        .all()
    )
    return {row.asset_id: row.last_seen_at for row in rows}


# === log export (tier 3) =====================================================

def request_log_export(db: Session, asset_id: int, requested_by_id: int,
                        date_from: date, date_to: date) -> EndpointLogExport:
    row = EndpointLogExport(
        asset_id=asset_id, requested_by_id=requested_by_id,
        date_from=date_from, date_to=date_to,
        status=EndpointLogExportStatus.PENDING,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def pending_export_for_asset(db: Session, asset_id: int) -> EndpointLogExport | None:
    """The device's poll loop calls this (indirectly, via the router) to
    see if a manager is waiting on a log pull. At most one pending export
    per asset is meaningful at a time -- the oldest wins."""
    return (
        db.query(EndpointLogExport)
        .filter(EndpointLogExport.asset_id == asset_id,
                EndpointLogExport.status == EndpointLogExportStatus.PENDING)
        .order_by(EndpointLogExport.requested_at.asc())
        .first()
    )


def complete_export(db: Session, export: EndpointLogExport, csv_text: str) -> EndpointLogExport:
    ttl_hours = get_export_ttl_hours(db)
    export.csv_data = _csv_safe(csv_text).encode("utf-8-sig")  # BOM so Excel opens Thai text correctly
    export.status = EndpointLogExportStatus.DONE
    export.completed_at = datetime.utcnow()
    export.expires_at = datetime.utcnow() + timedelta(hours=ttl_hours)
    db.commit()
    return export


def fail_export(db: Session, export: EndpointLogExport, error: str) -> EndpointLogExport:
    export.status = EndpointLogExportStatus.FAILED
    export.error = error[:2000]
    export.completed_at = datetime.utcnow()
    # Failed exports don't need to linger either -- same short TTL as a
    # successful one, counted from completion, so they don't accumulate.
    export.expires_at = datetime.utcnow() + timedelta(hours=get_export_ttl_hours(db))
    db.commit()
    return export


def cleanup_expired_exports(db: Session) -> int:
    """Deletes the DB blob for any export past its `expires_at`. Called
    from the existing daily warranty-checker loop (main.py) -- that loop
    only runs once/24h, so an export can in the worst case linger a few
    hours past its nominal TTL; judged acceptable for a disposable,
    re-fetchable-on-demand export rather than justifying a second thread.
    """
    count = (
        db.query(EndpointLogExport)
        .filter(EndpointLogExport.expires_at.isnot(None),
                EndpointLogExport.expires_at < datetime.utcnow())
        .delete(synchronize_session=False)
    )
    db.commit()
    return count
