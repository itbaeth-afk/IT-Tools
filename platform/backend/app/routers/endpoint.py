"""Device-facing API for the endpoint install-blocking service.

Talked to by the Windows service ported from BrokenHart's prototype
(`client/process-control-service/`, not yet network-enabled -- see
CLAUDE.md "Endpoint Control" and the integration plan). Every route here
is device-authenticated the same way `/exec` is (Bearer or the legacy
`?token=` shared secret), never a browser session -- there is no
`require_supervisor()` anywhere in this file. The supervisor-facing half
of this feature (Settings tab, requesting/downloading a log export) lives
in `web.py` instead, sharing business logic through `endpoint_control.py`.

Unlike `/exec`, auth failure here is a real HTTP 401, not a 200 with
`{"ok": false}` -- that shape is a documented `/exec`-only quirk, not one
worth copying into new endpoints (see CLAUDE.md "Endpoint Control" risk
notes).
"""
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from .. import endpoint_control
from ..config import get_settings
from ..database import get_db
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
    if token and token == settings.api_token:
        return

    raise HTTPException(status_code=401, detail="Unauthorized")


def _find_asset(db: Session, serial: str) -> Asset:
    asset = db.query(Asset).filter(Asset.serial_number == serial).first()
    if not asset:
        raise HTTPException(status_code=404, detail="Unknown device serial")
    return asset


@router.get("/rules")
def get_rules(serial: str, db: Session = Depends(get_db), _: None = Depends(require_device_auth)):
    """Polled periodically by the service. Returns the current block
    rules plus, if a Manager has requested a log pull for this device,
    the pending export's id + requested date range so the service knows
    what to upload next.
    """
    asset = _find_asset(db, serial)
    endpoint_control.touch_device_status(db, asset.id)
    db.commit()
    pending = endpoint_control.pending_export_for_asset(db, asset.id)
    return {
        "rules": endpoint_control.get_rules(db),
        "pendingExport": (
            {
                "id": pending.id,
                "dateFrom": pending.date_from.isoformat(),
                "dateTo": pending.date_to.isoformat(),
            }
            if pending else None
        ),
    }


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
