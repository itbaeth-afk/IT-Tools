"""Apps Script-compatible /exec endpoint.

The existing PowerShell collector talks to a Google Apps Script Web App that
accepts `{token, action, ...}` over GET (ping/getOptions/getAsset) and POST
(submit/addDepartment/addAntivirus). This router reproduces that exact contract
so the only change required on the client is the URL.
"""
from datetime import date, datetime

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..config import get_settings
from ..database import get_db
from ..models import Antivirus, Asset, AssetStatus, AssetType, Department
from ..util import asset_snapshot, log_asset_changes, parse_date, parse_dt, parse_storage

router = APIRouter()
settings = get_settings()

# Map the collector's JSON keys to Asset attributes. (Some collector fields
# fan out into multiple model columns -- handled below.)
FIELD_MAP = {
    "SerialNumber": "serial_number",
    "PCName": "pc_name",
    "User": "assigned_user",
    "Department": "department",
    "Email": "email",
    "Phone": "phone",
    "Mainboard": "mainboard",
    "BIOSVersion": "bios_version",
    "CPU": "cpu",
    "GPU": "gpu",
    "RAM": "ram",
    "RAMSlots": "ram_slots",
    "Storage": "storage",
    "OS": "os",
    "OSBuild": "os_build",
    "WindowsActivation": "windows_activation",
    "Antivirus": "antivirus",
    # date / datetime handled specially:
    "AVExpireDate": "antivirus_expiry",
    "LastSync": "last_sync",
}


def _fmt(v):
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, date):
        return v.strftime("%Y-%m-%d")
    return "" if v is None else v


def _asset_to_legacy_dict(a: Asset) -> dict:
    """Render an Asset back in the JSON shape the collector expects."""
    return {
        "SerialNumber": _fmt(a.serial_number),
        "PCName": _fmt(a.pc_name),
        "User": _fmt(a.assigned_user),
        "Department": _fmt(a.department),
        "Email": _fmt(a.email),
        "Phone": _fmt(a.phone),
        "Mainboard": _fmt(a.mainboard),
        "BIOSVersion": _fmt(a.bios_version),
        "CPU": _fmt(a.cpu),
        "GPU": _fmt(a.gpu),
        "RAM": _fmt(a.ram),
        "RAMSlots": _fmt(a.ram_slots),
        "Storage": _fmt(a.storage),
        "OS": _fmt(a.os),
        "OSBuild": _fmt(a.os_build),
        "WindowsActivation": _fmt(a.windows_activation),
        "Antivirus": _fmt(a.antivirus),
        "AVExpireDate": _fmt(a.antivirus_expiry),
        "LastSync": _fmt(a.last_sync),
    }


async def _read_params(request: Request) -> dict:
    if request.method == "POST":
        try:
            return await request.json()
        except Exception:
            return {}
    return dict(request.query_params)


def _get_options(db: Session) -> dict:
    depts = [d.name for d in db.query(Department).order_by(Department.name).all()]
    avs = [a.name for a in db.query(Antivirus).order_by(Antivirus.name).all()]
    emails = [
        row[0] for row in
        db.query(Asset.email)
        .filter(Asset.email.isnot(None), Asset.email != "")
        .distinct()
        .all()
    ]
    return {"ok": True, "departments": depts, "antiviruses": avs, "emails": emails}


def _get_asset(db: Session, serial: str | None) -> dict:
    if not serial:
        return {"ok": True, "asset": None}
    a = (
        db.query(Asset)
        .filter(Asset.serial_number == str(serial))
        .order_by(Asset.id)
        .first()
    )
    if not a:
        return {"ok": True, "asset": None}
    return {"ok": True, "asset": _asset_to_legacy_dict(a)}


def _submit(db: Session, data) -> dict:
    if not isinstance(data, dict) or not data.get("SerialNumber"):
        return {"ok": False, "error": "Missing SerialNumber"}
    serial = str(data["SerialNumber"])
    a = db.query(Asset).filter(Asset.serial_number == serial).first()
    is_new = a is None
    if is_new:
        a = Asset(serial_number=serial, status=AssetStatus.ACTIVE, asset_type=AssetType.PC)
        db.add(a)
        db.flush()  # so AssetHistory rows can reference a.id
        before = None
    else:
        before = asset_snapshot(a)

    for jkey, attr in FIELD_MAP.items():
        if jkey not in data:
            continue
        val = data[jkey]
        if val == "":
            val = None
        if attr == "antivirus_expiry":
            val = parse_date(val)
        elif attr == "last_sync":
            val = parse_dt(val)
        setattr(a, attr, val)

    # Derive storage_type / storage_capacity from the raw "Storage" string
    # when the inventory fields are empty (so the FIX-2025 view stays tidy).
    if a.storage and (not a.storage_type or not a.storage_capacity):
        st, cap = parse_storage(a.storage)
        a.storage_type = a.storage_type or st
        a.storage_capacity = a.storage_capacity or cap

    if not a.asset_type:
        a.asset_type = AssetType.PC
    if not a.status:
        a.status = AssetStatus.ACTIVE

    # Append AssetHistory rows for noteworthy changes (assignment, AV
    # renewal, status). actor is "collector" because this path is the
    # PowerShell .exe writing in.
    log_asset_changes(db, a, before, actor="collector")

    db.commit()
    return {"ok": True, "action": "inserted" if is_new else "updated"}


def _add_option(db: Session, model, name: str | None) -> dict:
    if not name or not str(name).strip():
        return {"ok": False, "error": "Empty name"}
    trimmed = str(name).strip()
    existing = (
        db.query(model)
        .filter(func.lower(model.name) == trimmed.lower())
        .first()
    )
    if existing:
        return {"ok": True, "added": False, "name": existing.name}
    db.add(model(name=trimmed))
    db.commit()
    return {"ok": True, "added": True, "name": trimmed}


def _remove_option(db: Session, model, name: str | None) -> dict:
    if not name or not str(name).strip():
        return {"ok": False, "error": "Empty name"}
    trimmed = str(name).strip()
    item = (
        db.query(model)
        .filter(func.lower(model.name) == trimmed.lower())
        .first()
    )
    if not item:
        return {"ok": True, "removed": False, "name": trimmed}
    db.delete(item)
    db.commit()
    return {"ok": True, "removed": True, "name": trimmed}


@router.api_route("/exec", methods=["GET", "POST"])
async def exec_endpoint(request: Request, db: Session = Depends(get_db)):
    params = await _read_params(request)
    if params.get("token") != settings.api_token:
        return JSONResponse({"ok": False, "error": "Unauthorized"}, status_code=200)

    action = params.get("action")
    if action == "ping":
        return {"ok": True, "version": 1}
    if action == "getOptions":
        return _get_options(db)
    if action == "getAsset":
        return _get_asset(db, params.get("serial"))
    if action == "submit":
        return _submit(db, params.get("data"))
    if action == "addDepartment":
        return _add_option(db, Department, params.get("name"))
    if action == "addAntivirus":
        return _add_option(db, Antivirus, params.get("name"))
    if action == "removeDepartment":
        return _remove_option(db, Department, params.get("name"))
    if action == "removeAntivirus":
        return _remove_option(db, Antivirus, params.get("name"))
    return {"ok": False, "error": f"Unknown action: {action}"}
