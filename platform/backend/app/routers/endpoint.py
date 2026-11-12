"""Device-facing API for the endpoint install-blocking service.

Two device-facing surfaces live here:

  * `/alert` and `/log-upload` -- REST routes built for the .NET
    process-control-service's WMI-based install blocking
    (`client/process-control-service/`), which stays purely local (no
    network code of its own). Unused by any current caller today but
    left in place, not deleted -- see CLAUDE.md "Endpoint Control" Phase
    4 for why (a plausible future tier-2 real-time block alert from
    Worker.cs, distinct from the dashboard-driven `install_activity`
    diff below). `GET /rules` -- the third original REST route, the
    poll-based rules/pending-export discovery mechanism -- was removed
    in Phase 4 once nothing called it any more (superseded entirely by
    `/ws`'s on-connect push, below).
  * `/ws`, the persistent WebSocket connection the Electron dashboard
    (`client/dashboard/`) opens instead of polling -- see CLAUDE.md
    "Endpoint Control" Phase 3, redesigned. Every route in this file is
    device-authenticated the same way `/exec` is (the legacy `?token=`
    shared secret), never a browser session -- there is no
    `require_supervisor()` anywhere in this file. The supervisor-facing
    half of this feature (Settings tab, requesting/downloading a log
    export) lives in `web.py` instead, sharing business logic through
    `endpoint_control.py`.

Unlike `/exec`, auth failure here is a real HTTP 401 (or, for the
websocket, a close with a 4xxx code), not a 200 with `{"ok": false}` --
that shape is a documented `/exec`-only quirk, not one worth copying into
new endpoints (see CLAUDE.md "Endpoint Control" risk notes).
"""
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from sqlalchemy.orm import Session

from .. import endpoint_control, remote_support, runtime_config
from ..config import get_settings
from ..database import SessionLocal, get_db
from ..models import Asset, EndpointLogExport, EndpointLogExportStatus

router = APIRouter(prefix="/api/endpoint", tags=["endpoint"])
settings = get_settings()


def require_device_auth(request: Request, db: Session = Depends(get_db)) -> None:
    """Same Bearer-or-legacy-token precedence as `/exec` (see
    `legacy.exec_endpoint`), but raises a real 401 on failure instead of
    returning `{"ok": false}` with HTTP 200 -- that response shape is an
    `/exec`-specific historical quirk (Apps Script compatibility), not
    something new endpoints should inherit.
    """
    from .auth_api import resolve_bearer

    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        raw = auth_header[7:].strip()
        if resolve_bearer(db, raw):
            return

    token = request.query_params.get("token")
    if token and (token == settings.api_token or token == runtime_config.endpoint_api_token(db)):
        return

    raise HTTPException(status_code=401, detail="Unauthorized")


def _find_asset(db: Session, serial: str) -> Asset:
    asset = db.query(Asset).filter(Asset.serial_number == serial).first()
    if not asset:
        raise HTTPException(status_code=404, detail="Unknown device serial")
    return asset


@router.post("/alert")
async def post_alert(request: Request, db: Session = Depends(get_db), _: None = Depends(require_device_auth)):
    """The service calls this the moment it blocks a process -- small,
    immediate, permanent (see tier 2 in endpoint_control.py). Body:
    {serial, processName, path, reason}.
    """
    body = await request.json()
    serial = (body.get("serial") or "").strip()
    if not serial:
        raise HTTPException(status_code=400, detail="serial is required")
    asset = _find_asset(db, serial)
    endpoint_control.fire_block_alert(
        db, asset,
        process_name=body.get("processName") or "unknown",
        path=body.get("path"),
        reason=body.get("reason") or "",
    )
    db.commit()  # web_notify() only db.add()s -- caller commits, same as every other call site
    return {"ok": True}


@router.post("/log-upload")
async def post_log_upload(request: Request, db: Session = Depends(get_db), _: None = Depends(require_device_auth)):
    """The service calls this once it's assembled the CSV for a pending
    export (from `/rules`'s `pendingExport`). Body: {serial, exportId, csv}
    on success, or {serial, exportId, error} if it couldn't produce one.
    """
    body = await request.json()
    serial = (body.get("serial") or "").strip()
    export_id = body.get("exportId")
    if not serial or not export_id:
        raise HTTPException(status_code=400, detail="serial and exportId are required")

    asset = _find_asset(db, serial)
    export = db.get(EndpointLogExport, export_id)
    if not export or export.asset_id != asset.id or export.status != EndpointLogExportStatus.PENDING:
        raise HTTPException(status_code=404, detail="No matching pending export for this device")

    error = body.get("error")
    if error:
        endpoint_control.fail_export(db, export, error)
    else:
        endpoint_control.complete_export(db, export, body.get("csv") or "")
    return {"ok": True}


@router.websocket("/ws")
async def device_ws(websocket: WebSocket, serial: str, token: str = ""):
    """Opened once by the Electron dashboard on launch and left open --
    see CLAUDE.md "Endpoint Control" Phase 3, redesigned, for why a
    persistent connection replaces polling here (avoids a LocalSystem/
    background-process-style fixed-interval outbound call, which reads as
    AV-suspicious beaconing regardless of payload). Auth is the query-param
    shared secret only (either the static .env API_TOKEN, or the DB-backed,
    Manager-regeneratable one from "Generate Api Key" -- see
    runtime_config.KEY_ENDPOINT_API_TOKEN) -- a background dashboard
    process has no browser session/Bearer token to present here, unlike
    the REST routes above.

    On connect: stamps `last_seen_at` (passive audit trail -- see
    endpoint_control.touch_device_status) and immediately pushes any
    already-pending export request, so a device that was offline when a
    Manager asked for a pull picks it up the moment it reconnects, with no
    poll loop anywhere. While connected, handles:
      * `export_result` -- the reply to a pushed export_request.
      * `install_activity` -- an unsolicited Pause Review diff report.
      * `status` -- read-only "is Process Control on right now" report,
        for pilot-vs-fleet visibility (never a remote control -- see
        endpoint_control.set_enforcement_status).
      * `remote_info` -- the device's RustDesk ID (see remote_support.py).
      * `ping` -- a lightweight keepalive; replies `pong`.
    """
    with SessionLocal() as db:
        token_ok = bool(token) and (
            token == settings.api_token or token == runtime_config.endpoint_api_token(db)
        )
        if not serial or not token_ok:
            await websocket.close(code=4401)
            return
        asset = db.query(Asset).filter(Asset.serial_number == serial).first()
        if not asset:
            await websocket.close(code=4404)
            return
        # Carry only the id past this block's session close, not the ORM
        # object itself -- a detached Asset can still return already-loaded
        # scalar columns (used below via push_export_request), but touching
        # a relationship like .employee on it (fire_install_activity_alert
        # does) would raise DetachedInstanceError once this session is gone.
        asset_id = asset.id

    await websocket.accept()
    endpoint_control.register_connection(serial, websocket)
    try:
        with SessionLocal() as db:
            endpoint_control.touch_device_status(db, asset_id)
            db.commit()
            pending = endpoint_control.pending_export_for_asset(db, asset_id)
            remote_frame = remote_support.config_frame(db)
        if pending:
            await endpoint_control.push_export_request(pending, serial)
        if remote_frame:
            await websocket.send_json(remote_frame)

        while True:
            msg = await websocket.receive_json()
            msg_type = msg.get("type")

            if msg_type == "export_result":
                export_id = msg.get("exportId")
                with SessionLocal() as db:
                    export = db.get(EndpointLogExport, export_id)
                    if (export and export.asset_id == asset_id
                            and export.status == EndpointLogExportStatus.PENDING):
                        error = msg.get("error")
                        if error:
                            endpoint_control.fail_export(db, export, error)
                        else:
                            endpoint_control.complete_export(db, export, msg.get("csv") or "")

            elif msg_type == "install_activity":
                with SessionLocal() as db:
                    fresh_asset = db.get(Asset, asset_id)
                    if fresh_asset:
                        endpoint_control.fire_install_activity_alert(
                            db, fresh_asset, msg.get("added") or [], msg.get("removed") or [],
                        )
                        db.commit()

            elif msg_type == "status":
                # Read-only visibility only -- see CLAUDE.md "Endpoint
                # Control" per-device enforcement status. The device's own
                # local dashboard remains the sole place enforcement is
                # actually turned on/off; this never writes anything back.
                enabled = msg.get("enabled")
                if isinstance(enabled, bool):
                    with SessionLocal() as db:
                        endpoint_control.set_enforcement_status(db, asset_id, enabled)
                        db.commit()

            elif msg_type == "remote_info":
                with SessionLocal() as db:
                    fresh_asset = db.get(Asset, asset_id)
                    if fresh_asset and remote_support.set_remote_id(db, fresh_asset, msg.get("rustdeskId")):
                        db.commit()

            elif msg_type == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    finally:
        endpoint_control.unregister_connection(serial, websocket)
