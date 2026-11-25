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

from .. import remote_support, runtime_config
from ..assignment import eligible_admins, web_notify
from ..config import get_settings
from ..database import get_db
from ..models import (
    Antivirus, Asset, AssetStatus, AssetType, AssetTypeOption, Branch, Department, Employee,
    WebNotificationKind,
)
from ..util import asset_snapshot, log_asset_changes, parse_date, parse_dt, parse_storage, to_gregorian_year

router = APIRouter()
settings = get_settings()

# Asset-level fields the collector sends. Person-level fields (User /
# Department / Email / Phone) are *not* in this map -- they go through
# _resolve_employee() and become Asset.employee_id instead.
FIELD_MAP = {
    "SerialNumber": "serial_number",
    "PCName": "pc_name",
    "Brand": "brand",
    "Model": "model",
    "Mainboard": "mainboard",
    "BIOSVersion": "bios_version",
    "CPU": "cpu",
    "CPUGen": "cpu_gen",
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
    "MacAddress": "mac_address",
}


def _resolve_employee(db: Session, data: dict,
                      *, create_if_missing: bool = True) -> Employee | None:
    """Find an existing Employee that matches the collector's user info,
    or (optionally) create a fresh row. Match order:

      1. by telegram_chat_id (unique, set by the user via /myid + Collector)
      2. by email (case-insensitive)
      3. by full name alone (case-insensitive) -- NOT name + department.
         The web add/edit forms treat an exact full-name match as always
         the same physical person (hard-blocked there, no confirm-anyway);
         this path has to agree, or the collector would keep creating a
         second row for someone who legitimately transferred departments
         (backfill() below updates department/branch from what the
         collector reports, same as it always has).
      4. otherwise insert a new row with whatever was supplied
         (skipped when create_if_missing=False -- used during the
         ownership-conflict check on re-submits, where we just want to
         know whether the incoming user is the SAME person as the
         asset's current owner without side-effecting a stray row).

    Returns None when the collector didn't supply a user name, OR when
    create_if_missing=False and no existing row matched.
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
        """Sync the matched Employee with what the collector currently
        reports. Collector is treated as the source of truth -- users
        self-service their own row (move desk, change branch, fix typos),
        and admins can still override via /assets/inbox or asset detail
        pages, so a stale value here doesn't get stuck. We ONLY skip
        a field when the collector sent it empty -- never use empty to
        wipe a known value, since collectors with missing fields
        (e.g. user left phone blank) shouldn't blank out HR's record."""
        if name and e.name != name:
            e.name = name
        if branch and e.branch != branch:
            e.branch = branch
        if department and e.department != department:
            e.department = department
        if phone and e.phone != phone:
            e.phone = phone
        if email and e.email != email:
            e.email = email
        if telegram_chat_id and e.telegram_chat_id != telegram_chat_id:
            e.telegram_chat_id = telegram_chat_id
        return e

    # Match priority: telegram_chat_id (unique) → email → full name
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

    e = db.query(Employee).filter(func.lower(Employee.name) == name.lower()).first()
    if e:
        return backfill(e)

    if not create_if_missing:
        return None

    e = Employee(name=name, email=email, department=department,
                 branch=branch, phone=phone,
                 telegram_chat_id=telegram_chat_id)
    db.add(e)
    db.flush()  # populate e.id
    return e


def _parse_battery_health(value) -> int | None:
    try:
        pct = round(float(str(value).strip().rstrip('%')))
    except (TypeError, ValueError, OverflowError):
        return None
    return min(max(pct, 0), 100)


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
        "Brand": _fmt(a.brand),
        "Model": _fmt(a.model),
        "Mainboard": _fmt(a.mainboard),
        "BIOSVersion": _fmt(a.bios_version),
        "CPU": _fmt(a.cpu),
        "CPUGen": _fmt(a.cpu_gen),
        "GPU": _fmt(a.gpu),
        "RAM": _fmt(a.ram),
        "RAMSlots": _fmt(a.ram_slots),
        "Storage": _fmt(a.storage),
        "OS": _fmt(a.os),
        "OSBuild": _fmt(a.os_build),
        "WindowsActivation": _fmt(a.windows_activation),
        "MacAddress": _fmt(a.mac_address),
        "BatteryHealth": "" if a.battery_health is None else str(a.battery_health),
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
    branches = [b.name for b in db.query(Branch).filter(Branch.enabled == True).order_by(Branch.name).all()]
    avs = [a.name for a in db.query(Antivirus).order_by(Antivirus.name).all()]
    emails = [
        row[0] for row in
        db.query(Employee.email)
        .filter(Employee.email.isnot(None), Employee.email != "")
        .distinct()
        .all()
    ]
    employees = [
        {
            "name": e.name,
            "department": e.department or "",
            "branch": e.branch or "",
            "email": e.email or "",
            "phone": e.phone or "",
            "telegram_chat_id": e.telegram_chat_id or "",
        }
        for e in db.query(Employee)
        .filter(Employee.is_active == True)
        .order_by(Employee.name)
        .all()
    ]
    # Enabled-only, admin-managed asset-type list (Settings -> ตัวเลือก -> ประเภทอุปกรณ์) -- feeds
    # Endpoint Smart Guard's System Info asset-type picker. See _submit()'s own AssetType handling
    # below, which re-validates against this exact same live list server-side.
    asset_types = [
        t.name for t in db.query(AssetTypeOption)
        .filter(AssetTypeOption.enabled == True)
        .order_by(AssetTypeOption.sort_order, AssetTypeOption.name)
        .all()
    ]
    return {
        "ok": True,
        "departments": depts,
        "branches": branches,
        "antiviruses": avs,
        "emails": emails,
        "employees": employees,
        "asset_types": asset_types,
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
            val = parse_date(to_gregorian_year(val))
        elif attr == "last_sync":
            val = parse_dt(to_gregorian_year(val))
        setattr(a, attr, val)
    # Not in FIELD_MAP: an empty RemoteID (RustDesk not installed yet, or the old collector,
    # which never sends it) must not wipe an ID the device or an admin already stored.
    remote_support.set_remote_id(db, a, data.get("RemoteID"))
    # Also outside FIELD_MAP for the same reason: a failed battery read sends nothing (or "")
    # and must not wipe the last good value.
    battery = _parse_battery_health(data.get("BatteryHealth"))
    if battery is not None:
        a.battery_health = battery

    # Stock mode: IT just wants to register the hardware while it sits in
    # storage. Leave employee unset and force status to Available so the
    # device shows up in the "in stock" filter.
    stock_only = bool(data.get("StockOnly"))
    if stock_only:
        a.employee_id = None
        if a.status != AssetStatus.REPAIR:
            a.status = AssetStatus.AVAILABLE
    else:
        # Ownership-conflict guard for RE-SUBMITS of an existing asset.
        # Rules (per user request):
        #   * new asset → just resolve+assign (existing behaviour)
        #   * existing asset, no current owner → assign incoming
        #   * existing asset, current owner == incoming → allow, update
        #     hardware fields freely (RAM upgrade, +SSD, etc.)
        #   * existing asset, current owner != incoming (or incoming
        #     doesn't match any known employee) → BLOCK with a 409-style
        #     error that names the current owner so the user can ask
        #     admin to move/delete it first.
        if not is_new and a.employee_id is not None:
            incoming = _resolve_employee(db, data, create_if_missing=False)
            if incoming is None or incoming.id != a.employee_id:
                current = db.get(Employee, a.employee_id)
                cur_name = (current.name if current else "(ไม่ทราบ)")
                cur_dept = (current.department if current else "") or "-"
                cur_branch = (current.branch if current else "") or "-"
                incoming_name = (data.get("User") or "").strip() or "(ไม่ระบุ)"
                return {
                    "ok": False,
                    "error": "ownership_conflict",
                    "message": (
                        f"เลขเครื่อง {serial} มีเจ้าของอยู่แล้ว: "
                        f"{cur_name} (แผนก {cur_dept} / สาขา {cur_branch}).\n"
                        f"ข้อมูลที่ส่งมา (User: {incoming_name}) "
                        f"ไม่ตรงกับเจ้าของในระบบ\n\n"
                        f"กรุณาแจ้งแอดมินให้ย้ายเครื่องหรือลบเจ้าของเดิมก่อน"
                    ),
                    "current_owner": {
                        "name": cur_name,
                        "department": current.department if current else None,
                        "branch": current.branch if current else None,
                    },
                }
            # Same owner -- backfill new fields from collector and keep going
            # (already handled inside _resolve_employee's backfill).

        # Resolve / create the Employee that owns this device, then point
        # the asset at them. Person-level columns no longer live on Asset.
        employee = _resolve_employee(db, data, create_if_missing=True)
        if employee is not None:
            a.employee_id = employee.id
            if a.status == AssetStatus.AVAILABLE:
                a.status = AssetStatus.ACTIVE
        if not a.status:
            a.status = AssetStatus.ACTIVE

    # Asset type: only ever honored on a brand-new asset, and only when it matches a currently
    # enabled AssetTypeOption -- never trust the posted value blindly, and never let a resync
    # silently overwrite an admin's later correction (asset_type isn't in FIELD_MAP for exactly
    # this reason -- that loop's unconditional setattr has no "only if new" gate). Endpoint Smart
    # Guard sends its WMI-detected-then-technician-confirmed value here; the old collector .exe and
    # any client that omits this key fall straight through to the "if not a.asset_type" PC default
    # below, unchanged.
    if is_new:
        posted_type = str(data.get("AssetType") or "").strip()
        if posted_type:
            valid_types = {
                t.name for t in db.query(AssetTypeOption)
                .filter(AssetTypeOption.enabled == True).all()
            }
            if posted_type in valid_types:
                a.asset_type = posted_type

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

    # Bell notification for every eligible admin when a brand-new asset
    # lands in PENDING -- they used to have no clue something showed up
    # in the inbox unless they happened to glance at the sidebar badge.
    if is_new and a.status == AssetStatus.PENDING:
        who = (data.get("User") or "").strip() or "Collector"
        device = a.pc_name or a.serial_number or f"#{a.id}"
        title = f"อุปกรณ์ใหม่รออนุมัติ · {device}"
        # "กดเพื่อตรวจสอบและอนุมัติ" used to be appended here -- made sense as
        # a call-to-action on the clickable web bell row, but reads as a dead
        # instruction on its Telegram mirror where nothing is clickable. The
        # title already says "รออนุมัติ", so it's dropped in favor of just
        # who submitted it, which reads fine on both channels.
        body = f"ส่งมาจาก {who}"
        link = "/assets/inbox"
        for admin in eligible_admins(db):
            web_notify(db, admin.id, WebNotificationKind.ASSET_PENDING,
                       title=title, body=body, link=link)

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

    legacy_token_ok = bool(params.get("token")) and (
        params["token"] == settings.api_token
        or params["token"] == runtime_config.endpoint_api_token(db)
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
