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
from ..models import Antivirus, Asset, AssetStatus, AssetType, Branch, Department, Employee
from ..util import asset_snapshot, log_asset_changes, parse_date, parse_dt, parse_storage

router = APIRouter()
settings = get_settings()

# Asset-level fields the collector sends. Person-level fields (User /
# Department / Email / Phone) are *not* in this map -- they go through
# _resolve_employee() and become Asset.employee_id instead.
FIELD_MAP = {
    "SerialNumber": "serial_number",
    "PCName": "pc_name",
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


def _resolve_employee(db: Session, data: dict) -> Employee | None:
    """Find an existing Employee that matches the collector's user info,
    or create a fresh row. Match order:

      1. by email (case-insensitive) — most reliable identifier
      2. by name + department (case-insensitive)
      3. otherwise insert a new row with whatever was supplied

    Returns None when the collector didn't supply a user name (manual
    PCs in a stockroom, for example -- the Asset will be left
    unassigned).
    """
    name = (data.get("User") or "").strip()
    if not name:
        return None
    email = (data.get("Email") or "").strip() or None
    department = (data.get("Department") or "").strip() or None
    branch = (data.get("Branch") or "").strip() or None
    phone = (data.get("Phone") or "").strip() or None
    telegram_chat_id = (data.get("TelegramChatId") or "").strip() or None

    def backfill(e: Employee) -> Employee:
        """Update missing fields from collector payload — never overwrite
        non-empty data (HR is the source of truth, collector backfills)."""
        if branch and not e.branch:           e.branch = branch
        if department and not e.department:   e.department = department
        if phone and not e.phone:             e.phone = phone
        if email and not e.email:             e.email = email
        if telegram_chat_id and not e.telegram_chat_id:
            e.telegram_chat_id = telegram_chat_id
        return e

    # Match priority: telegram_chat_id (unique) → email → name+dept
    if telegram_chat_id:
        e = (db.query(Employee)
             .filter(Employee.telegram_chat_id == telegram_chat_id)
             .first())
        if e:
            return backfill(e)

    if email:
        e = (db.query(Employee)
             .filter(func.lower(Employee.email) == email.lower())
             .first())
        if e:
            return backfill(e)

    q = db.query(Employee).filter(func.lower(Employee.name) == name.lower())
    if department:
        q = q.filter(func.lower(Employee.department) == department.lower())
    e = q.first()
    if e:
        return backfill(e)

    e = Employee(name=name, email=email, department=department,
                 branch=branch, phone=phone,
                 telegram_chat_id=telegram_chat_id)
    db.add(e)
    db.flush()  # populate e.id
    return e


def _fmt(v):
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, date):
        return v.strftime("%Y-%m-%d")
    return "" if v is None else v


def _asset_to_legacy_dict(a: Asset) -> dict:
    """Render an Asset back in the JSON shape the collector expects.

    User-side fields are pulled from the linked Employee row when present,
    so the collector still sees the same User/Email/Phone/Department keys
    it always has.
    """
    emp = a.employee
    return {
        "SerialNumber": _fmt(a.serial_number),
        "PCName": _fmt(a.pc_name),
        "User":     _fmt(emp.name if emp else ""),
        "Department": _fmt(emp.department if emp else ""),
        "Branch":   _fmt(emp.branch if emp else ""),
        "Email":    _fmt(emp.email if emp else ""),
        "Phone":    _fmt(emp.phone if emp else ""),
        "TelegramChatId": _fmt(emp.telegram_chat_id if emp else ""),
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
    branches = [b.name for b in db.query(Branch).order_by(Branch.name).all()]
    avs = [a.name for a in db.query(Antivirus).order_by(Antivirus.name).all()]
    # The collector autocompletes Email from values we've seen before; pull
    # from Employee.email now that asset rows no longer carry user info.
    emails = [
        row[0] for row in
        db.query(Employee.email)
        .filter(Employee.email.isnot(None), Employee.email != "")
        .distinct()
        .all()
    ]
    return {
        "ok": True,
        "departments": depts,
        "branches": branches,
        "antiviruses": avs,
        "emails": emails,
    }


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


def _submit(db: Session, data, actor: str = "collector") -> dict:
    if not isinstance(data, dict) or not data.get("SerialNumber"):
        return {"ok": False, "error": "Missing SerialNumber"}
    serial = str(data["SerialNumber"])
    a = db.query(Asset).filter(Asset.serial_number == serial).first()
    is_new = a is None
    if is_new:
        # New collector submissions land in PENDING so admin can review
        # them in the "อนุมัติอุปกรณ์" inbox before they hit the live list.
        # Re-submits of an existing asset (admin already approved) keep
        # their current status.
        a = Asset(serial_number=serial, status=AssetStatus.PENDING, asset_type=AssetType.PC)
        db.add(a)
        db.flush()  # so AssetHistory rows can reference a.id
        before = None
    else:
        before = asset_snapshot(a)

    # Asset-level hardware/OS/AV fields come from FIELD_MAP.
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

    # Stock mode: IT just wants to register the hardware while it sits in
    # storage. Leave employee unset and force status to Available so the
    # device shows up in the "in stock" filter.
    stock_only = bool(data.get("StockOnly"))
    if stock_only:
        a.employee_id = None
        if a.status != AssetStatus.REPAIR:
            a.status = AssetStatus.AVAILABLE
    else:
        # Resolve / create the Employee that owns this device, then point
        # the asset at them. Person-level columns no longer live on Asset.
        employee = _resolve_employee(db, data)
        if employee is not None:
            a.employee_id = employee.id
            if a.status == AssetStatus.AVAILABLE:
                a.status = AssetStatus.ACTIVE
        if not a.status:
            a.status = AssetStatus.ACTIVE

    # Derive storage_type / storage_capacity from the raw "Storage" string
    # when the inventory fields are empty (so the FIX-2025 view stays tidy).
    if a.storage and (not a.storage_type or not a.storage_capacity):
        st, cap = parse_storage(a.storage)
        a.storage_type = a.storage_type or st
        a.storage_capacity = a.storage_capacity or cap

    if not a.asset_type:
        a.asset_type = AssetType.PC

    # Append AssetHistory rows for noteworthy changes (assignment, AV
    # renewal, status). actor is "collector" because this path is the
    # PowerShell .exe writing in.
    # `actor` is "legacy" when /exec was authed via the static API token,
    # or the User.username when a Bearer token was used. Lets `AssetHistory`
    # show who pushed the row in.
    log_asset_changes(db, a, before, actor=actor or "collector")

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
    """Auth precedence:
       1. Authorization: Bearer <token>   (Phase B — per-user, ties to User row)
       2. ?token=<legacy_api_token>       (Phase A — static shared secret, deprecated)

    During the migration window both work. Once every .exe in the field
    has been rebuilt with login, the legacy path can be retired by
    setting `api_token=""` in config.
    """
    from .auth_api import resolve_bearer
    params = await _read_params(request)

    # Try Bearer first
    auth_header = request.headers.get("authorization", "")
    bearer_user = None
    if auth_header.lower().startswith("bearer "):
        raw = auth_header[7:].strip()
        bearer_user = resolve_bearer(db, raw)

    legacy_token_ok = (
        params.get("token") and params["token"] == settings.api_token
    )

    if not bearer_user and not legacy_token_ok:
        return JSONResponse({"ok": False, "error": "Unauthorized"}, status_code=200)

    # Audit attribution: prefer the actual logged-in user when Bearer was used,
    # else "legacy" so the /exec submit logs distinguish the two paths.
    request.state.exec_actor = (
        bearer_user.username if bearer_user else "legacy"
    )

    action = params.get("action")
    if action == "ping":
        return {"ok": True, "version": 1}
    if action == "getOptions":
        return _get_options(db)
    if action == "getAsset":
        return _get_asset(db, params.get("serial"))
    if action == "submit":
        return _submit(db, params.get("data"),
                       actor=getattr(request.state, "exec_actor", "collector"))
    if action == "addDepartment":
        return _add_option(db, Department, params.get("name"))
    if action == "addAntivirus":
        return _add_option(db, Antivirus, params.get("name"))
    if action == "addBranch":
        return _add_option(db, Branch, params.get("name"))
    if action == "removeDepartment":
        return _remove_option(db, Department, params.get("name"))
    if action == "removeAntivirus":
        return _remove_option(db, Antivirus, params.get("name"))
    if action == "removeBranch":
        return _remove_option(db, Branch, params.get("name"))
    return {"ok": False, "error": f"Unknown action: {action}"}
