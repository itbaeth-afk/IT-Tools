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
import re
from datetime import date, datetime, timedelta

from fastapi import WebSocket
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

KEY_NOTIFY_ENABLED = "endpoint_notify_enabled"
KEY_EXPORT_TTL_HOURS = "endpoint_export_ttl_hours"
DEFAULT_EXPORT_TTL_HOURS = 48

# Strips characters invalid in XML 1.0 / liable to break a CSV viewer --
# same lesson as `web.py`'s `_xlsx_safe()`: a stray control byte in
# WMI-sourced text (window titles, process paths) 500'd an entire export
# once already. Defined locally rather than importing web.py's private
# helper, to keep this module's only dependency direction into web.py at
# zero (web.py imports this module, not the other way around).
_ILLEGAL_CHARACTERS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _csv_safe(value: str) -> str:
    return _ILLEGAL_CHARACTERS_RE.sub("", value) if isinstance(value, str) else value


# === org-wide config (Setting key/value, no new table) ======================
# Block rules themselves (trusted folders, blocked filenames/extensions,
# command patterns, the org-wide "enabled" enforcement switch) used to live
# here too, editable from Settings -> Endpoint Control -- removed in Phase 4
# (see CLAUDE.md "Endpoint Control") once Phase 3's local-primary pivot made
# them dead weight: each device's own dashboard is the actual source of
# truth for its block rules now, and nothing anywhere ever read the central
# copy for real enforcement (confirmed by grep before removing it -- only
# the settings-tab UI and the since-deleted `GET /api/endpoint/rules` route
# ever touched it). `notifyEnabled` and the export TTL below are the two
# genuine central concerns left: whether Managers get pinged, and how long
# a pulled log sticks around.

def notify_enabled(db: Session) -> bool:
    return runtime_config.get_value(db, KEY_NOTIFY_ENABLED, "1") == "1"


def set_notify_enabled(db: Session, enabled: bool) -> None:
    runtime_config.set_value(db, KEY_NOTIFY_ENABLED, "1" if enabled else "0")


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

    No-ops entirely if the org-wide notify switch is off -- alerting and
    enforcement are deliberately separate concerns (enforcement is local-
    primary now, see the module-level comment above notify_enabled()).
    """
    if not notify_enabled(db):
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


# === live device connections (WebSocket) ====================================
# See CLAUDE.md "Endpoint Control" -- Phase 3, redesigned. A device (the
# Electron dashboard, not the .NET process-control-service, which stays
# purely local) opens exactly one persistent connection to
# `routers/endpoint.py`'s `/api/endpoint/ws` on launch and leaves it open,
# instead of polling on an interval -- avoids the "LocalSystem service
# beaconing out on a fixed schedule" AV-heuristic concern that superseded
# the first Phase 3 attempt, and lets a Manager's export request reach an
# online device immediately instead of waiting for its next poll.
#
# A plain in-process dict is a safe registry here specifically because
# `platform/backend/Dockerfile`'s CMD runs bare `uvicorn app.main:app` with
# no `--workers` flag -- exactly one process, so this can never get split
# across workers that can't see each other. If that ever changes, this
# needs a real pub/sub (Redis, etc.) instead.
_connections: dict[str, WebSocket] = {}


def register_connection(serial: str, ws: WebSocket) -> None:
    _connections[serial] = ws


def unregister_connection(serial: str, ws: WebSocket) -> None:
    # Only clear the slot if it's still this exact connection -- a fast
    # reconnect can already have replaced it by the time the old
    # connection's own disconnect handling runs.
    if _connections.get(serial) is ws:
        del _connections[serial]


def is_connected(serial: str | None) -> bool:
    return bool(serial) and serial in _connections


def connected_serials() -> list[str]:
    return list(_connections)


async def send_frame(serial: str | None, frame: dict) -> bool:
    """Sends one JSON frame to `serial`'s live connection, if any. Returns
    False (never raises) when the device isn't connected or the send fails
    mid-flight (peer just dropped)."""
    ws = _connections.get(serial) if serial else None
    if not ws:
        return False
    try:
        await ws.send_json(frame)
        return True
    except Exception:
        return False


async def push_export_request(export: EndpointLogExport, serial: str | None) -> bool:
    """Sends an export_request frame to `serial`'s live connection, if any.
    On False the caller leaves the export PENDING, which is picked up
    automatically the next time this device's websocket connects (see
    routers/endpoint.py).
    """
    return await send_frame(serial, {
        "type": "export_request",
        "exportId": export.id,
        "dateFrom": export.date_from.isoformat(),
        "dateTo": export.date_to.isoformat(),
    })


# === alerts (tier 2b) — install activity while unprotected ==================

def fire_install_activity_alert(db: Session, asset: Asset,
                                 added: list[dict], removed: list[dict]) -> None:
    """A Process Control disable-or-pause -> [programs installed/removed
    while unprotected] -> re-enable cycle just completed on `asset` (pushed
    over the websocket as an `install_activity` message -- see
    routers/endpoint.py). `added`/`removed` are the dashboard's own Pause
    Review diff (name/version/publisher dicts), not a per-block stream --
    see CLAUDE.md "Endpoint Control" Phase 3, redesigned, requirement 3.
    No-ops on an empty diff (e.g. the "just turned protection on" report,
    which carries no diff at all) and on the same `notifyEnabled` gate as
    fire_block_alert() -- alerting is a separate switch from enforcement.
    """
    if not added and not removed:
        return
    if not notify_enabled(db):
        return
    who = (asset.employee.name if asset.employee else None) or asset.pc_name or asset.device_code or f"#{asset.id}"
    parts = []
    if added:
        names = ", ".join(p.get("name", "?") for p in added[:5])
        more = f" และอีก {len(added) - 5} รายการ" if len(added) > 5 else ""
        parts.append(f"ติดตั้งเพิ่ม: {names}{more}")
    if removed:
        names = ", ".join(p.get("name", "?") for p in removed[:5])
        more = f" และอีก {len(removed) - 5} รายการ" if len(removed) > 5 else ""
        parts.append(f"ถอนการติดตั้ง: {names}{more}")
    title = f"มีการเปลี่ยนแปลงโปรแกรมขณะปิดการป้องกัน: {who}"
    body = " | ".join(parts)
    link = f"/assets/{asset.id}"
    supervisor_ids = [
        row[0] for row in
        db.query(User.id).filter(User.role == UserRole.SUPERVISOR, User.is_active.is_(True)).all()
    ]
    for uid in supervisor_ids:
        web_notify(db, uid, WebNotificationKind.ENDPOINT_INSTALL_ACTIVITY, title, body=body, link=link)


# === online/offline (last-seen audit trail) =================================
# "Online" itself is now the live websocket registry above (is_connected),
# not this -- but `last_seen_at` stays a useful passive record ("when did
# this device last actually check in") alongside the real-time badge, so
# the table/column are kept rather than retired.

def touch_device_status(db: Session, asset_id: int) -> None:
    """Called every time a device's websocket connects. Caller commits."""
    row = db.get(EndpointDeviceStatus, asset_id)
    if row:
        row.last_seen_at = datetime.utcnow()
    else:
        db.add(EndpointDeviceStatus(asset_id=asset_id, last_seen_at=datetime.utcnow()))


def is_online(last_seen_at: datetime | None) -> bool:
    return bool(last_seen_at and datetime.utcnow() - last_seen_at < ONLINE_THRESHOLD)


def set_enforcement_status(db: Session, asset_id: int, enabled: bool) -> None:
    """A device just told the server (over the websocket, `{"type":
    "status", "enabled": ...}`) whether its own local Process Control is
    currently on -- read-only visibility for pilot-vs-fleet rollout, see
    CLAUDE.md "Endpoint Control". Never changes enforcement itself; the
    device's own dashboard is the only place that happens. Caller commits.
    """
    row = db.get(EndpointDeviceStatus, asset_id)
    if row:
        row.process_control_enabled = enabled
    else:
        db.add(EndpointDeviceStatus(asset_id=asset_id, process_control_enabled=enabled))


def device_statuses(db: Session, asset_ids: list[int]) -> dict[int, EndpointDeviceStatus]:
    """Bulk lookup for a device-list page -- one query instead of N+1 per
    asset. Returns the whole row (last_seen_at + process_control_enabled),
    not just the timestamp -- callers read `.last_seen_at`/
    `.process_control_enabled` off whatever this returns for a given asset
    id, or treat a missing key as "never connected, nothing reported"."""
    if not asset_ids:
        return {}
    rows = (
        db.query(EndpointDeviceStatus)
        .filter(EndpointDeviceStatus.asset_id.in_(asset_ids))
        .all()
    )
    return {row.asset_id: row for row in rows}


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
