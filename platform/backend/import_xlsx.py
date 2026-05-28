"""One-shot importer for the user's existing IT-asset spreadsheets.

Loads two source files (paths configurable on the command line):

  * 'FIX บัญชีรายชื่ออุปกรณ 2025.xlsx' / sheet "IT Assets" — the FIX-2025 layout
    (22 columns, PCs + notebooks + network gear).
  * 'บัญชีรายชื่ออุปกรณ์ IT.xlsx' / sheets Monitor / Printer / ups — the older
    workbook, used only for asset types missing from the FIX file.

Upsert logic:
  * If a row has a serial number, upsert by serial_number.
  * Otherwise upsert by device_code (auto-generated for monitors/printers/UPS
    when blank, e.g. MON_001 / PRN_001 / UPS_001).

Usage:
    python import_xlsx.py [docs_dir]
"""
from __future__ import annotations

import sys
from pathlib import Path

import openpyxl

from app.database import Base, SessionLocal, engine
from app.models import Asset, AssetStatus, AssetType
from app.util import parse_date, to_int

# Map asset-type values found in spreadsheets -> our canonical AssetType.
TYPE_ALIASES = {
    "tools": AssetType.NETWORK,
    "network": AssetType.NETWORK,
    "pc": AssetType.PC,
    "computer": AssetType.PC,
    "notebook": AssetType.NOTEBOOK,
    "laptop": AssetType.NOTEBOOK,
    "monitor": AssetType.MONITOR,
    "printer": AssetType.PRINTER,
    "ups": AssetType.UPS,
    "server": AssetType.SERVER,
}


def _norm_type(value: str | None) -> str:
    if not value:
        return AssetType.OTHER
    return TYPE_ALIASES.get(str(value).strip().lower(), AssetType.OTHER)


def _norm(v):
    if v is None:
        return None
    s = str(v).strip()
    if not s or s.upper() in ("N/A", "NA", "-"):
        return None
    return s


def _next_code(db, prefix: str) -> str:
    """Pick the next free DEVICE_CODE for a given prefix (MON_001, ...)."""
    existing = (
        db.query(Asset.device_code)
        .filter(Asset.device_code.like(f"{prefix}_%"))
        .all()
    )
    used = set()
    for (code,) in existing:
        try:
            used.add(int(str(code).split("_", 1)[1]))
        except (ValueError, IndexError):
            pass
    n = 1
    while n in used:
        n += 1
    return f"{prefix}_{n:03d}"


def _find_asset(db, *, serial: str | None, device_code: str | None) -> Asset | None:
    if serial:
        a = db.query(Asset).filter(Asset.serial_number == serial).first()
        if a:
            return a
    if device_code:
        return db.query(Asset).filter(Asset.device_code == device_code).first()
    return None


def _set_if(asset: Asset, attr: str, value) -> None:
    if value is None or value == "":
        return
    setattr(asset, attr, value)


# ---------------------------------------------------------------------------
def import_fix_2025(db, path: Path) -> int:
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb["IT Assets "] if "IT Assets " in wb.sheetnames else wb["IT Assets"]

    headers = [
        (c.value or "").strip() if isinstance(c.value, str) else ""
        for c in next(ws.iter_rows(min_row=1, max_row=1))
    ]
    idx = {h: i for i, h in enumerate(headers)}

    def col(row, name):
        i = idx.get(name)
        return _norm(row[i]) if i is not None and i < len(row) else None

    count = 0
    for row in ws.iter_rows(min_row=2, values_only=True):
        if not any(row):
            continue
        serial = col(row, "Serial Number")
        device_code = col(row, "Device Code")
        if not serial and not device_code:
            continue

        asset = _find_asset(db, serial=serial, device_code=device_code)
        if not asset:
            asset = Asset()
            db.add(asset)

        _set_if(asset, "status", col(row, "Status") or AssetStatus.ACTIVE)
        _set_if(asset, "asset_type", _norm_type(col(row, "Asset Type")))
        _set_if(asset, "device_code", device_code)
        _set_if(asset, "assigned_user", col(row, "Assigned User"))
        _set_if(asset, "department", col(row, "Department"))
        _set_if(asset, "email", col(row, "Email"))
        _set_if(asset, "phone", col(row, "Phone Number"))
        _set_if(asset, "brand", col(row, "Brand"))
        _set_if(asset, "model", col(row, "Model"))
        _set_if(asset, "serial_number", serial)
        _set_if(asset, "cpu", col(row, "CPU"))
        _set_if(asset, "cpu_gen", col(row, "Gen"))
        _set_if(asset, "ram", col(row, "RAM"))
        _set_if(asset, "storage_type", col(row, "Storage Type"))
        _set_if(asset, "storage_capacity", col(row, "Storage Capacity"))
        _set_if(asset, "os", col(row, "OS"))
        _set_if(asset, "antivirus_expiry", parse_date(col(row, "Antivirus Expiry")))
        # Antivirus Count column in the FIX-2025 sheet is treated as the
        # initial renewal counter (so importing a sheet that already says
        # "3" lands as antivirus_renewal_count=3).
        n = to_int(col(row, "Antivirus Count"))
        if n is not None:
            _set_if(asset, "antivirus_renewal_count", n)
        _set_if(asset, "purchase_date", parse_date(col(row, "Purchase Date")))
        _set_if(asset, "warranty_expiry", parse_date(col(row, "Warranty Expiry")))
        _set_if(asset, "remote_id", col(row, "Remote ID"))
        _set_if(asset, "supplier", col(row, "Supplier"))
        count += 1

    db.commit()
    return count


def import_old_secondary(db, path: Path) -> int:
    """Pulls Monitor / Printer / ups sheets from the older workbook.

    Skips the 'Computer' sheet (the FIX-2025 file is the canonical PC source).
    """
    wb = openpyxl.load_workbook(path, data_only=True)
    plan = [
        ("Monitor", AssetType.MONITOR, "MON"),
        ("Printer", AssetType.PRINTER, "PRN"),
        ("ups", AssetType.UPS, "UPS"),
    ]

    total = 0
    for sheet_name, atype, prefix in plan:
        if sheet_name not in wb.sheetnames:
            continue
        ws = wb[sheet_name]

        # Find the header row (these old sheets pad with blank rows + a title).
        header_row = None
        for r in ws.iter_rows(min_row=1, max_row=10, values_only=True):
            if r and "Item" in [str(c).strip() if c else "" for c in r]:
                header_row = r
                break
        if not header_row:
            continue
        headers = [(c or "").strip() if isinstance(c, str) else "" for c in header_row]
        idx = {h: i for i, h in enumerate(headers)}

        def get(row, name):
            i = idx.get(name)
            return _norm(row[i]) if i is not None and i < len(row) else None

        start_row = list(ws.iter_rows(values_only=True)).index(header_row) + 2
        for row in ws.iter_rows(min_row=start_row, values_only=True):
            if not any(row):
                continue
            equipment = get(row, "Equipment")
            if not equipment:
                continue
            serial = get(row, "Seril Number") or get(row, "Serial Number")
            brand = get(row, "Brand Name")
            model = get(row, "Model")
            owner = get(row, "Owner or User")
            dept = get(row, "Department")
            size = get(row, "Size")  # monitor only

            # Pad model with size for monitors (the FIX layout has no size col).
            if size and model:
                model = f"{model} ({size})"
            elif size:
                model = size

            asset = _find_asset(db, serial=serial, device_code=None)
            if not asset:
                asset = Asset(asset_type=atype, status=AssetStatus.ACTIVE,
                              device_code=_next_code(db, prefix))
                db.add(asset)
                db.flush()  # so subsequent _next_code calls see it
            _set_if(asset, "brand", brand)
            _set_if(asset, "model", model)
            _set_if(asset, "serial_number", serial)
            _set_if(asset, "assigned_user", owner)
            _set_if(asset, "department", dept)
            total += 1

        db.commit()
    return total


def main() -> None:
    docs_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("../docs")
    docs_dir = docs_dir.resolve()
    print(f"docs dir: {docs_dir}")

    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        fix = docs_dir / "FIX บัญชีรายชื่ออุปกรณ 2025.xlsx"
        if fix.exists():
            n = import_fix_2025(db, fix)
            print(f"FIX 2025: {n} rows")
        else:
            print(f"missing: {fix.name}")

        old = docs_dir / "บัญชีรายชื่ออุปกรณ์ IT.xlsx"
        if old.exists():
            n = import_old_secondary(db, old)
            print(f"old workbook (Monitor/Printer/UPS): {n} rows")
        else:
            print(f"missing: {old.name}")

        total = db.query(Asset).count()
        print(f"total assets in DB: {total}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
