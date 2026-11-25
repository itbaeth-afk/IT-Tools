"""Database models + the small string-constant "enums" they use.

Enums are plain strings (not SQLAlchemy Enum types) so the schema stays
portable between sqlite and postgres without migration headaches.

The Asset model follows the user's "IT Assets" spreadsheet layout (the FIX-2025
sheet) as a superset, plus the extra hardware fields the PowerShell collector
auto-detects. The Ticket model follows the F-IT-01 paper repair form.
"""
from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.mysql import LONGBLOB
from sqlalchemy.orm import relationship
from pgvector.sqlalchemy import Vector

from .ai_providers import EMBED_DIM
from .database import Base

# AI Mode's similar-case embedding column. A real pgvector column on
# Postgres (the only dialect AI Mode runs on -- see CLAUDE.md "AI Mode
# knowledge base" and its 2026-09-04 pgvector migration) so ranking can
# happen in SQL via the `<=>` operator; on the MySQL rollback path and the
# SQLite dev DB it falls back to plain `Text` (same JSON-encoded-list
# storage this column used before the migration) so `create_all()` never
# breaks on either -- `Vector`'s DDL (`VECTOR(768)`) isn't valid syntax on
# either engine. AI Mode is gated off entirely on non-Postgres
# (`runtime_config.ai_config()`), so nothing ever writes/reads through the
# Text fallback in practice; it only exists so the table can still be
# created at all when this code runs against a non-Postgres DB.
_EmbeddingType = Vector(EMBED_DIM).with_variant(Text(), "mysql").with_variant(Text(), "sqlite")

# Binary columns holding real files (signatures, logos, fonts). Plain
# `LargeBinary` maps to MySQL BLOB, which caps at 64KB -- too small for a
# 300KB signature or a 500KB logo (it would silently fail to store). The
# MySQL variant is LONGBLOB (4GB ceiling); on SQLite (dev) LargeBinary/BLOB
# already has no small limit, so the variant only kicks in on MySQL.
_BigBinary = LargeBinary().with_variant(LONGBLOB(), "mysql")


# --- string "enums" ---------------------------------------------------------
class Role:
    """Legacy alias used by ticket UI strings; the User model uses UserRole
    (which has the same supervisor/admin values).
    """
    SUPERVISOR = "supervisor"
    ADMIN = "admin"
    ALL = (SUPERVISOR, ADMIN)


class AssetStatus:
    PENDING = "Pending"       # เพิ่งส่งจาก collector ครั้งแรก รอ admin อนุมัติ
    ACTIVE = "Active"
    AVAILABLE = "Available"   # ว่าง / เหลือในสต็อก รอจ่ายให้ผู้ใช้
    REPAIR = "Repair"
    SPARE = "Spare"           # สำรอง (เก็บไว้, อาจยังไม่พร้อมจ่าย)
    INACTIVE = "Inactive"
    RETIRED = "Retired"
    ALL = (PENDING, ACTIVE, AVAILABLE, REPAIR, SPARE, INACTIVE, RETIRED)


class AssetEventType:
    CREATED = "created"
    ASSIGNMENT = "assignment"        # assigned_user changed
    AV_RENEWAL = "av_renewal"        # antivirus_expiry pushed forward
    STATUS_CHANGE = "status_change"
    NOTE = "note"
    REMOTE_SUPPORT = "remote_support"  # IT opened a RustDesk session to this machine
    ALL = (CREATED, ASSIGNMENT, AV_RENEWAL, STATUS_CHANGE, NOTE, REMOTE_SUPPORT)
    LABELS = {
        CREATED: "สร้างรายการ",
        ASSIGNMENT: "เปลี่ยนผู้ใช้งาน",
        AV_RENEWAL: "ต่ออายุ Antivirus",
        STATUS_CHANGE: "เปลี่ยนสถานะ",
        NOTE: "บันทึก",
        REMOTE_SUPPORT: "Remote Support",
    }


class StockMasterKind:
    """Admin-managed pick lists for the IT-equipment stock (StockMaster.kind).
    Category used to be a hardcoded 8-value enum; it is a master list now,
    so both dropdowns on the item form are editable."""
    CATEGORY = "category"
    UNIT = "unit"
    ALL = (CATEGORY, UNIT)
    LABELS = {
        CATEGORY: "หมวดหมู่",
        UNIT: "หน่วยนับ",
    }


class StockDocType:
    IN = "in"          # รับเข้า
    OUT = "out"        # เบิก/ยืม
    RETURN = "return"  # รับคืน
    ALL = (IN, OUT, RETURN)
    LABELS = {IN: "รับเข้า", OUT: "เบิก/ยืม", RETURN: "รับคืน"}
    PREFIX = {IN: "IN", OUT: "IS", RETURN: "RC"}


DEFAULT_CONSUMABLE_CATEGORY = "อื่น ๆ"


class AssetType:
    """Kept as plain string constants for internal fallback defaults only
    (the Asset.asset_type column default, the "OTHER if empty" fallback in
    asset_new_submit(), the Excel-import alias table) -- the admin-facing
    list of types is now the AssetTypeOption table below. Same pattern as
    TicketResult being kept as bare constants after TicketResultOption
    replaced it as the live, editable source of truth."""
    PC = "PC"
    NOTEBOOK = "Notebook"
    MONITOR = "Monitor"
    PRINTER = "Printer"
    UPS = "UPS"
    NETWORK = "Network"     # switches / APs (the sheet calls these "Tools")
    SERVER = "Server"
    OTHER = "Other"
    ALL = (PC, NOTEBOOK, MONITOR, PRINTER, UPS, NETWORK, SERVER, OTHER)


class AssetTypeOption(Base):
    """Admin-managed asset type list (Settings -> ตัวเลือก). Replaces the old
    hardcoded AssetType.ALL as the source of truth for what appears in the
    "ประเภทอุปกรณ์" pickers -- same "one small dedicated table per concept"
    convention as Department/Branch/Antivirus, not one shared/polymorphic
    table. `enabled` is a soft-disable (like Branch) rather than a hard
    delete, so historical assets keep a readable type even after an admin
    retires it from new-asset pickers. `is_system` protects the seeded
    "Other" row specifically -- application code (asset_new_submit()'s
    empty-value fallback, legacy.py's collector-submit fallback) depends on
    a row named "Other" always existing, so it can never be disabled or
    deleted."""
    __tablename__ = "asset_type_options"
    id = Column(Integer, primary_key=True)
    name = Column(String(50), unique=True, nullable=False)
    enabled = Column(Boolean, default=True, nullable=False)
    is_system = Column(Boolean, default=False, nullable=False)
    sort_order = Column(Integer, default=0, nullable=False)
    created_at = Column(DateTime, server_default=func.now())


class TicketStatus:
    """Three states, deliberately coarse. The user asked for "กำลังทำ /
    งานค้าง / เสร็จแล้ว" and not the previous 7-way breakdown -- so the
    in-pool / assigned / waiting-for-parts variants all live under
    STALLED, and resolved / closed / cancelled all live under DONE.
    Displayed as "กำลังดำเนินการ" (see STATUS_LABELS / STATUS_LABEL) even
    though the constant name and this comment still say WORKING/กำลังทำ --
    only the user-facing label changed, not the 3-state model.
    """
    STALLED = "stalled"          # งานค้าง: in pool, assigned-but-not-started,
                                 #          or paused waiting for parts/user
    WORKING = "working"          # กำลังดำเนินการ: admin is actively on it
    DONE = "done"                # เสร็จแล้ว: resolved / closed / cancelled
    OPEN_STATES = (STALLED, WORKING)
    ALL = (STALLED, WORKING, DONE)


class TicketCategory:
    NETWORK = "network"     # Internet หรือ Network down
    HARDWARE = "hardware"   # คอมพิวเตอร์และอุปกรณ์ต่อพ่วง
    SOFTWARE = "software"   # โปรแกรมต่างๆ
    OTHER = "other"         # อื่น ๆ
    ALL = (NETWORK, HARDWARE, SOFTWARE, OTHER)


class TicketResult:
    """Literal `value` identifiers for the 3 built-in, always-seeded
    TicketResultOption rows (see that model below) -- kept as plain
    constants (not a full behavior-holding class anymore) only for the
    handful of spots that still need to name one of these 3 specifically
    (seeding, and DUPLICATE's hardcoded downtime=None special case in
    ticket_resolve()). Everything else (which values exist, whether a
    given value requires root_cause, counts in MTTR, etc.) now comes from
    TicketResultOption rows, admin-managed from Settings, not this class.
    """
    DONE = "done"                     # เสร็จสิ้น ปิดงาน
    DUPLICATE = "duplicate"           # งานซ้ำ (ปิดโดยไม่บันทึก IATF, downtime เป็น NULL เสมอ)
    WAITING_PARTS = "waiting_parts"   # รออะไหล่
    # Fallback display labels for `Ticket.result` values that predate the
    # TicketResultOption table (old rows written before the 2026-09-01
    # "เสร็จสิ้น (เก่า)" naming ever existed as an admin-managed option) --
    # looked up only when no live TicketResultOption row matches the value,
    # so historical tickets keep rendering a Thai label instead of the raw
    # DB string.
    LEGACY_LABELS = {
        "resolved": "เสร็จสิ้น (เก่า)",
        "breakdown": "Break Down (เก่า)",
    }


class TicketResultOption(Base):
    """Admin-managed "ผลการดำเนินการ" options for the ticket resolve form
    (Settings → ตัวเลือก) -- replaces what used to be the hardcoded
    TicketResult.ALL/LABELS. The 3 built-ins (เสร็จสิ้น/งานซ้ำ/รออะไหล่,
    `is_system=True`) are auto-seeded on boot (see main.py) with `value`
    fixed to TicketResult.DONE/DUPLICATE/WAITING_PARTS -- every other spot
    in the app that special-cases one of these 3 literal strings keeps
    working unchanged. A custom option added later (e.g. "ส่งเคลมประกัน")
    gets a freshly generated `value` slug and is otherwise a first-class
    row with the exact same flags as a built-in one.

    Each flag is independently admin-configurable (explicit design
    decision, not derived from another) so a new custom option can mix and
    match freely -- e.g. "ส่งเคลมประกัน" might skip Root Cause but still
    count toward MTTR, unlike "งานซ้ำ" which skips both.
    """
    __tablename__ = "ticket_result_options"
    id = Column(Integer, primary_key=True)
    name = Column(String(100), unique=True, nullable=False)
    value = Column(String(50), unique=True, nullable=False)
    requires_root_cause = Column(Boolean, default=True, nullable=False)
    count_in_mttr = Column(Boolean, default=True, nullable=False)
    include_in_ai = Column(Boolean, default=True, nullable=False)
    allow_save = Column(Boolean, default=True, nullable=False)
    allow_save_and_close = Column(Boolean, default=True, nullable=False)
    is_system = Column(Boolean, default=False, nullable=False)
    enabled = Column(Boolean, default=True, nullable=False)
    sort_order = Column(Integer, default=0, nullable=False)
    created_at = Column(DateTime, server_default=func.now())


class Priority:
    LOW = "low"          # ต่ำ
    NORMAL = "normal"    # ปกติ
    HIGH = "high"        # ด่วน
    ALL = (LOW, NORMAL, HIGH)
    LABELS = {LOW: "ต่ำ", NORMAL: "ปกติ", HIGH: "ด่วน"}


class AssignmentMode:
    ROUND_ROBIN = "round_robin"  # auto-assign to next admin in rotation
    SELF_PULL = "self_pull"      # tickets sit in a pool; admins claim them
    ALL = (ROUND_ROBIN, SELF_PULL)


class EventType:
    CREATED = "created"
    ASSIGNED = "assigned"
    CLAIMED = "claimed"
    REASSIGNED = "reassigned"
    STATUS_CHANGED = "status_changed"
    COMMENT = "comment"
    VERIFIER_CHANGED = "verifier_changed"


# --- lookup tables ----------------------------------------------------------
class Department(Base):
    __tablename__ = "departments"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), unique=True, nullable=False)
    # Optional asset-tag prefix (e.g. "PL", "ENG") -- when set, new assets
    # linked to an employee in this department get an auto-generated
    # Asset.device_code ("PL-001", "PL-002", ...) instead of requiring the
    # admin to type one by hand. See _next_device_code() in routers/web.py.
    code_prefix = Column(String(20))
    created_at = Column(DateTime, server_default=func.now())


class Antivirus(Base):
    __tablename__ = "antiviruses"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), unique=True, nullable=False)
    created_at = Column(DateTime, server_default=func.now())


# --- core entities ----------------------------------------------------------
class Asset(Base):
    """One row per IT asset (PC, notebook, monitor, printer, UPS, network gear).

    PCs are auto-populated by the PowerShell collector (keyed on serial_number);
    other equipment is added/edited in the dashboard (keyed on device_code).

    Person-level data (name / email / phone / department / branch) used to
    live as denormalised strings on each row. They now live on the linked
    `Employee` row -- one person, many devices, one place to edit.
    """
    __tablename__ = "assets"
    id = Column(Integer, primary_key=True)

    # --- inventory / management fields ---
    status = Column(String(20), default=AssetStatus.ACTIVE)
    asset_type = Column(String(30), default=AssetType.PC)
    device_code = Column(String(100), unique=True)      # asset tag e.g. AC1_001
    employee_id = Column(Integer, ForeignKey("employees.id"))  # NULL = unassigned/Available
    brand = Column(String(200))
    model = Column(String(200))
    serial_number = Column(String(200), index=True)      # collector upsert key
    cpu = Column(String(300))
    cpu_gen = Column(String(50))                         # "GEN 11"
    ram = Column(String(100))
    storage_type = Column(String(50))
    storage_capacity = Column(String(500))
    os = Column(String(200))
    antivirus = Column(String(200))
    antivirus_expiry = Column(Date, index=True)
    # Auto-incremented every time antivirus_expiry moves forward (collector
    # or web edit). Replaces the old manual antivirus_count field.
    antivirus_renewal_count = Column(Integer, default=0, nullable=False)
    purchase_date = Column(Date)
    warranty_expiry = Column(Date, index=True)
    remote_id = Column(String(100))                      # AnyDesk / RustDesk id
    supplier = Column(String(400))

    # --- extra fields the collector detects (kept, shown in detail view) ---
    pc_name = Column(String(200))                        # Windows COMPUTERNAME
    mainboard = Column(String(300))
    bios_version = Column(String(200))
    gpu = Column(String(400))
    ram_slots = Column(String(50))
    storage = Column(String(500))
    os_build = Column(String(100))
    windows_activation = Column(String(100))
    mac_address = Column(String(300))
    # Battery health % = full-charge / design capacity (powercfg battery report), capped at
    # 100; NULL for machines without a battery or before the device first reports it.
    battery_health = Column(Integer)

    # last_sync is read by the "stale sync" alert chip on the dashboard;
    # the *_expiry columns above already index=True for the same reason.
    last_sync = Column(DateTime, index=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    tickets = relationship("Ticket", back_populates="asset")
    employee = relationship("Employee", back_populates="assets")
    history = relationship(
        "AssetHistory",
        back_populates="asset",
        order_by="AssetHistory.created_at.desc()",
        cascade="all, delete-orphan",
    )

    @property
    def label(self) -> str:
        return self.device_code or self.pc_name or self.serial_number or f"#{self.id}"


class AssetHistory(Base):
    """Audit trail for a single asset. Drives the "ประวัติการใช้งาน"
    section on the asset detail page — every assignment change, AV
    renewal, status change appends one row here. Append-only, never
    edited. created_at is the read key (ordered desc on detail page).
    """
    __tablename__ = "asset_history"
    id = Column(Integer, primary_key=True)
    asset_id = Column(Integer, ForeignKey("assets.id"), nullable=False, index=True)
    type = Column(String(30), nullable=False)
    summary = Column(String(500))
    note = Column(Text)
    actor = Column(String(200))   # username, "collector", or "system"
    created_at = Column(DateTime, server_default=func.now(), index=True)

    asset = relationship("Asset", back_populates="history")


class Consumable(Base):
    """One IT-equipment stock item (mouse, keyboard, monitor, ...).
    stock_qty is maintained incrementally by the stock documents (รับเข้า/
    เบิก-ยืม/คืน) that touch it -- every change goes through one
    ConsumableIssue movement line. requires_return marks equipment that is
    lent and comes back (a monitor) rather than issued for good (a mouse):
    issuing it always records a loan.

    Columns added for the stock module (control_code .. is_active) are
    created on existing databases by main.py's _ensure_columns(), since
    create_all() never adds columns to a table that already exists.
    """
    __tablename__ = "consumables"
    id = Column(Integer, primary_key=True)
    control_code = Column(String(50), index=True)        # รหัสอุปกรณ์
    name = Column(String(200), nullable=False)
    category = Column(String(100), default=DEFAULT_CONSUMABLE_CATEGORY, nullable=False)
    requires_return = Column(Boolean, default=False, server_default="0", nullable=False)
    brand = Column(String(100))
    model = Column(String(200))
    unit = Column(String(20), default="ชิ้น", nullable=False)
    stock_qty = Column(Integer, default=0, nullable=False)
    low_stock_threshold = Column(Integer, default=5, nullable=False)  # Safety Stock
    image = Column(_BigBinary)
    image_mime = Column(String(30))
    is_active = Column(Boolean, default=True, server_default="1", nullable=False)
    note = Column(Text)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    issues = relationship(
        "ConsumableIssue",
        back_populates="consumable",
        order_by="ConsumableIssue.issued_at.desc()",
        cascade="all, delete-orphan",
    )


class StockMaster(Base):
    """Editable pick-list values for the stock module, one table for every
    list (kind = StockMasterKind.*). Stored on items as plain text, so
    renaming a value here does not rewrite items already using the old one
    -- same "string, not FK" convention as Employee.department."""
    __tablename__ = "stock_masters"
    __table_args__ = (UniqueConstraint("kind", "name", name="uq_stock_master_kind_name"),)
    id = Column(Integer, primary_key=True)
    kind = Column(String(30), nullable=False, index=True)
    name = Column(String(100), nullable=False)
    sort_order = Column(Integer, default=0, nullable=False)
    enabled = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, server_default=func.now())


class StockDocument(Base):
    """One stock document (IN0001 รับเข้า / IS0001 เบิก-ยืม / RC0001 คืน).
    Its lines are ConsumableIssue rows (document_id)."""
    __tablename__ = "stock_documents"
    id = Column(Integer, primary_key=True)
    doc_no = Column(String(30), unique=True, nullable=False, index=True)
    doc_type = Column(String(10), nullable=False, index=True)
    doc_date = Column(Date, nullable=False, index=True)
    department = Column(String(200))
    person = Column(String(200), index=True)     # ผู้รับเข้า / ผู้ขอเบิก / ผู้คืน
    note = Column(Text)
    created_by = Column(String(200))
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    lines = relationship(
        "ConsumableIssue", back_populates="document",
        order_by="ConsumableIssue.id",
    )


class ConsumableIssue(Base):
    """One stock movement line. Historically "เบิก" only (hence the name);
    `movement` now covers every direction: in (+), out (-), return (+).
    Rows created before the stock module carry movement='out' via the
    column's server default, which is exactly what they were.

    An `out` line with is_borrow=True is a loan: return lines point back at
    it via return_of_id and accumulate into returned_qty, so
    qty - returned_qty is what is still on loan (อยู่ระหว่างยืม).
    """
    __tablename__ = "consumable_issues"
    id = Column(Integer, primary_key=True)
    consumable_id = Column(Integer, ForeignKey("consumables.id"), nullable=False, index=True)
    asset_id = Column(Integer, ForeignKey("assets.id"), nullable=True, index=True)  # set when issued from an asset's page
    document_id = Column(Integer, ForeignKey("stock_documents.id"), nullable=True, index=True)
    movement = Column(String(10), default="out", server_default="out", nullable=False, index=True)
    issued_to = Column(String(200), nullable=False, index=True)  # person (free text)
    department = Column(String(200))
    qty = Column(Integer, default=1, nullable=False)
    unit = Column(String(20))
    is_borrow = Column(Boolean, default=False, server_default="0", nullable=False)
    returned_qty = Column(Integer, default=0, server_default="0", nullable=False)
    return_of_id = Column(Integer, ForeignKey("consumable_issues.id"), nullable=True, index=True)
    note = Column(Text)
    issued_by = Column(String(200))     # admin username
    issued_at = Column(DateTime, server_default=func.now(), index=True)

    consumable = relationship("Consumable", back_populates="issues")
    asset = relationship("Asset")
    document = relationship("StockDocument", back_populates="lines")
    return_of = relationship("ConsumableIssue", remote_side=[id])


# NOTE: The old Staff table has been folded into User. A logged-in
# dashboard user is the same person who handles tickets and receives
# Telegram notifications -- one identity, no duplicate row to keep in
# sync. The relevant fields (telegram_chat_id, is_available, role)
# now live on User; assignments reference users.id directly.


class Employee(Base):
    """End-user of an IT asset and submitter of repair tickets.

    Single source of truth for person-level data. The PowerShell collector
    creates/matches rows here when it submits, and the Telegram bot
    (Phase 3) sets telegram_chat_id on /start. One Employee can own many
    Assets; one Asset is owned by zero or one Employee.
    """
    __tablename__ = "employees"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False, index=True)
    department = Column(String(200), index=True)
    branch = Column(String(50))                          # Fac.1 / Fac.2 / ...
    # email is not DB-unique on purpose: admins can knowingly save a
    # duplicate email (warned + must confirm at the form level -- see
    # employees_new / employees_edit in routers/web.py). A hard DB
    # constraint would 500 on that confirm-anyway path.
    # telegram_chat_id stays DB-unique -- it's the identity key
    # _resolve_employee() (legacy.py) matches on first, so a duplicate would
    # make bot/ticket routing ambiguous. The form still warns on a clash,
    # but there is no confirm-anyway override for this field.
    email = Column(String(200), index=True)               # primary lookup key
    phone = Column(String(100))
    telegram_chat_id = Column(String(50), unique=True)     # set by bot /start
    is_active = Column(Boolean, default=True, nullable=False)
    note = Column(Text)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    assets = relationship("Asset", back_populates="employee")


class Branch(Base):
    """Office branches / sites (e.g., Fac.1, Fac.2). Admins manage the
    list from Settings → ตัวเลือก."""
    __tablename__ = "branches"
    id = Column(Integer, primary_key=True)
    name = Column(String(50), unique=True, nullable=False)
    enabled = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, server_default=func.now())


class TicketTopic(Base):
    """Pre-defined repair topics — the only thing a Telegram-bot reporter can
    pick from. Keeping intake "topic-only" (no free text) keeps the bot
    robust and the analytics meaningful.

    Admins manage the list from Settings → หัวข้อแจ้งซ่อม. Each topic carries
    a default category + priority so the resulting ticket is routed right
    from the moment it's created.
    """
    __tablename__ = "ticket_topics"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), unique=True, nullable=False)
    category = Column(String(20), default=TicketCategory.OTHER, nullable=False)
    priority = Column(String(20), default=Priority.NORMAL, nullable=False)
    description = Column(Text)
    is_active = Column(Boolean, default=True, nullable=False, index=True)
    sort_order = Column(Integer, default=0, nullable=False)
    created_at = Column(DateTime, server_default=func.now())


class Ticket(Base):
    """A repair ticket, modelled on the F-IT-01 form."""
    __tablename__ = "tickets"
    id = Column(Integer, primary_key=True)
    code = Column(String(30), unique=True, nullable=False)
    asset_id = Column(Integer, ForeignKey("assets.id"))
    employee_id = Column(Integer, ForeignKey("employees.id"))  # who reported it
    # Set when the ticket was created via the Telegram bot's topic picker.
    # Web-created tickets leave this NULL and use the free-text title field.
    topic_id = Column(Integer, ForeignKey("ticket_topics.id"))

    # snapshot of reporter info at the time the ticket was filed (denormalised
    # so the ticket still reads naturally even if the employee row later
    # changes name / department)
    reporter_name = Column(String(200))
    reporter_contact = Column(String(200))
    department = Column(String(200))
    branch = Column(String(50))
    category = Column(String(20), default=TicketCategory.OTHER)
    title = Column(String(300), nullable=False)
    description = Column(Text)
    priority = Column(String(20), default=Priority.NORMAL, index=True)
    due_date = Column(Date, index=True)                    # "ด่วน ภายในวันที่"

    # workflow — indexed for the dashboard's by-status / overdue queries
    status = Column(String(20), default=TicketStatus.STALLED, nullable=False, index=True)
    assigned_user_id = Column(Integer, ForeignKey("users.id"), index=True)

    # IT side of the form
    resolution = Column(Text)                            # ได้ดำเนินการแก้ไข
    root_cause = Column(Text)                            # สาเหตุที่แท้จริง (IATF 10.2)
    preventive_action = Column(Text)                     # การป้องกันไม่ให้เกิดซ้ำ (IATF 10.2)
    spare_parts = Column(String(500))                    # อะไหล่/วัสดุที่ใช้
    downtime_minutes = Column(Integer)                   # เวลาหยุดทำงาน (IATF 8.5.1.5)
    result = Column(String(20))                          # resolved / breakdown
    verified_by = Column(String(200))                    # ผู้ตรวจสอบ (display name snapshot)
    # A per-ticket verifier OVERRIDE -- NULL means "use the org-wide
    # KEY_VERIFIER_SIGNATURE_USER_ID default", set only via the manager-
    # only "ตั้งผู้ตรวจสอบเป็นตัวเอง" button on ticket_detail.html (never by
    # ticket_resolve() itself). See CLAUDE.md "'ผู้ตรวจสอบ' -- org-wide
    # default + per-ticket override" -- both the printed name and the
    # printed signature are always resolved from the SAME account
    # (whichever `_resolve_ticket_verifier()` returns), so they can never
    # disagree.
    verified_by_user_id = Column(Integer, ForeignKey("users.id"), index=True)

    # created_at / resolved_at drive the dashboard trend chart; indexing
    # them keeps the per-day rollup queries fast even with 50k+ tickets.
    created_at = Column(DateTime, server_default=func.now(), index=True)
    assigned_at = Column(DateTime)
    started_at = Column(DateTime)
    resolved_at = Column(DateTime, index=True)
    closed_at = Column(DateTime)

    asset = relationship("Asset", back_populates="tickets")
    assignee = relationship("User", back_populates="tickets", foreign_keys=[assigned_user_id])
    verified_by_user = relationship("User", foreign_keys=[verified_by_user_id])
    employee = relationship("Employee")
    topic = relationship("TicketTopic")
    events = relationship(
        "TicketEvent",
        back_populates="ticket",
        order_by="TicketEvent.created_at",
        cascade="all, delete-orphan",
    )
    resolution_logs = relationship(
        "TicketResolutionLog",
        back_populates="ticket",
        order_by="TicketResolutionLog.created_at",
        cascade="all, delete-orphan",
    )


class TicketEvent(Base):
    """Audit trail: every status change, claim, reassign, and comment.

    This table grows roughly 5-10x faster than `tickets` itself, so the
    indexes are important. created_at is the sort key for the Dashboard's
    "กิจกรรมล่าสุด" feed.
    """
    __tablename__ = "ticket_events"
    id = Column(Integer, primary_key=True)
    ticket_id = Column(Integer, ForeignKey("tickets.id"), nullable=False, index=True)
    actor = Column(String(200))     # staff name, "system", or reporter
    type = Column(String(30))
    from_status = Column(String(20))
    to_status = Column(String(20))
    note = Column(Text)
    created_at = Column(DateTime, server_default=func.now(), index=True)

    ticket = relationship("Ticket", back_populates="events")


class TicketResolutionLog(Base):
    """One append-only entry per resolve-form submit ("บันทึก" /
    "บันทึกและปิดงาน") -- the "สรุปการดำเนินการ" box's own log.

    `Ticket.resolution`/`.root_cause`/etc stay the *current* snapshot
    (still what print/Telegram/AI indexing read), but this table is never
    overwritten on a new submit: a fresh row is inserted every time,
    tagged with whichever TicketResultOption value was selected for that
    submit, so a "รออะไหล่" entry and a later "เสร็จสิ้น" entry both stay
    visible side by side instead of one silently replacing the other.

    Only a Manager (supervisor) can edit an existing entry's text after
    the fact -- an Admin sees it read-only. `edited_by`/`edited_at` record
    who last changed it; `revisions` keeps every prior version so the
    original wording is never actually lost, just superseded.
    """
    __tablename__ = "ticket_resolution_logs"
    id = Column(Integer, primary_key=True)
    ticket_id = Column(Integer, ForeignKey("tickets.id"), nullable=False, index=True)
    action = Column(String(20), nullable=False)  # "save" | "save_and_close"
    result = Column(String(20))                  # TicketResultOption.value at the time
    resolution = Column(Text)
    actor = Column(String(200))                  # who submitted this entry
    created_at = Column(DateTime, server_default=func.now(), index=True)
    edited_by = Column(String(200))
    edited_at = Column(DateTime)
    edit_reason = Column(Text)                    # why the *latest* edit was made -- required at edit time

    ticket = relationship("Ticket", back_populates="resolution_logs")
    revisions = relationship(
        "TicketResolutionLogRevision",
        back_populates="log",
        order_by="TicketResolutionLogRevision.created_at",
        cascade="all, delete-orphan",
    )


class TicketResolutionLogRevision(Base):
    """Snapshot of a TicketResolutionLog's text right before a Manager
    edit overwrote it -- lets anyone viewing the ticket open and read
    what the entry said before the edit, who changed it, and why
    (`reason` is required at edit time -- see the resolve-form's
    resolution-log edit route).
    """
    __tablename__ = "ticket_resolution_log_revisions"
    id = Column(Integer, primary_key=True)
    log_id = Column(Integer, ForeignKey("ticket_resolution_logs.id"), nullable=False, index=True)
    resolution = Column(Text)     # the text as it read before this edit
    reason = Column(Text)         # why this edit was made
    edited_by = Column(String(200))
    created_at = Column(DateTime, server_default=func.now(), index=True)

    log = relationship("TicketResolutionLog", back_populates="revisions")


class Setting(Base):
    """Simple key/value store (assignment_mode, round_robin_last_id, ...).

    `value` is Text (not a short varchar) because AI Mode API keys can run
    well past 200 chars for some providers — widening this once removes
    the ceiling for every current and future key in this table.
    """
    __tablename__ = "settings"
    key = Column(String(50), primary_key=True)
    value = Column(Text)


class Branding(Base):
    """Singleton (id always 1) holding the uploaded logo shown on the login
    page, the QR "Smart Login" page, and above the app name in the sidebar.

    A raw image can't live in the `settings` key/value table -- `value` is
    Text (64KB ceiling on MySQL) and a base64'd PNG would overflow it -- so
    the bytes get their own column here, same "store in the DB, not on the
    container's ephemeral disk" reasoning as `User.signature`. The name's
    font/colour/effect are plain short strings and DO stay in `settings`
    (see runtime_config brand keys); only the binary needs this table.
    """
    __tablename__ = "branding"
    id = Column(Integer, primary_key=True)
    logo = Column(_BigBinary)
    logo_mime = Column(String(30))
    # Optional uploaded font for the app name. Served via @font-face so the
    # name looks identical on every viewer's device regardless of what fonts
    # they have installed (a web page can't rely on client-side fonts). The
    # CSS family name is a fixed constant ("BrandCustomFont"); font_name just
    # keeps the original filename to show in Settings.
    font_file = Column(_BigBinary)
    font_mime = Column(String(50))
    font_name = Column(String(120))


class PrintTemplateSourceType:
    """How the uploaded template file should be interpreted at render time."""
    IMAGE = "image"
    PDF = "pdf"
    EXCEL = "excel"
    ALL = (IMAGE, PDF, EXCEL)


class PrintTemplate(Base):
    """An org's own uploaded repair-ticket paper form (see CLAUDE.md "Print
    template designer"). `source_file` is the original upload as-is --
    for PDF/image sources it doubles as the print-time background; for
    Excel it's opened fresh and filled with real values on demand rather
    than converted to an image (keeps the org's original cell formatting/
    borders/merges exact instead of rasterizing them away).

    Only one row may have `is_active = True` at a time -- enforced in the
    route, not a DB constraint, same "app-level, not schema-level" choice
    already made for AssignmentMode/Setting single-row conventions.
    """
    __tablename__ = "print_templates"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False)
    source_type = Column(String(10), nullable=False)  # PrintTemplateSourceType
    source_file = Column(_BigBinary, nullable=False)
    source_mime = Column(String(100))
    source_filename = Column(String(300))
    # Resolved physical page size in mm regardless of how it was chosen
    # (named preset, custom, or auto-detected from the file) -- the
    # renderer only ever reads these two numbers, never re-derives them.
    page_width_mm = Column(Integer, nullable=False)
    page_height_mm = Column(Integer, nullable=False)
    page_count = Column(Integer, default=1, nullable=False)  # PDF only; 1 otherwise
    is_active = Column(Boolean, default=False, nullable=False, index=True)
    created_by = Column(String(200))
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    fields = relationship("PrintTemplateField", backref="template",
                           cascade="all, delete-orphan", order_by="PrintTemplateField.id")


class PrintTemplateField(Base):
    """One marked region on a PrintTemplate, bound to a field_key from the
    catalog in `print_templates.py` (never a raw expression the admin
    types -- see CLAUDE.md, this is the template-injection boundary).

    Coordinate mode (image/pdf source): x/y/width/height are percentages
    of the page (0-100), not pixels, so the same marker is resolution-
    independent between the tagging preview and the print-time render.
    Cell mode (excel source): sheet_name + cell_ref (e.g. "B4") instead.
    """
    __tablename__ = "print_template_fields"
    id = Column(Integer, primary_key=True)
    template_id = Column(Integer, ForeignKey("print_templates.id"), nullable=False, index=True)
    field_key = Column(String(60), nullable=False)  # e.g. "ticket.root_cause", "custom_static"
    # Only set for enum/checkbox-style fields (ticket.priority_mark,
    # ticket.category_mark, result.mark) -- the mark only renders when the
    # ticket's live value matches this, since one physical checkbox on the
    # paper form represents exactly one possible value.
    expected_value = Column(String(60))
    custom_label = Column(String(200))   # only when field_key == "custom_static"
    custom_text = Column(Text)           # only when field_key == "custom_static"
    erase_background = Column(Boolean, default=False, nullable=False)

    page_number = Column(Integer, default=1, nullable=False)  # coordinate mode, PDF only
    x_pct = Column(Integer)       # coordinate mode: 0-1000 (one decimal of %, stored *10)
    y_pct = Column(Integer)
    width_pct = Column(Integer)
    height_pct = Column(Integer)
    font_size_pt = Column(Integer, default=10, nullable=False)
    align = Column(String(10), default="left", nullable=False)  # left/center/right

    sheet_name = Column(String(120))   # cell mode
    cell_ref = Column(String(20))      # cell mode, e.g. "B4"

    created_at = Column(DateTime, server_default=func.now())


class KnowledgeSource:
    """Where a TicketKnowledge row's problem/solution text came from."""
    TICKET = "ticket"
    IMPORT = "import"
    ALL = (TICKET, IMPORT)


class KnowledgeImportBatch(Base):
    """One row per Excel legacy-case import run — lets an admin see (or, via
    the rows it owns, remove) a specific import without touching real
    Ticket data. `column_mapping` is stored purely for audit ("what did we
    tell it 'problem'/'solution' meant") — never read back programmatically.
    """
    __tablename__ = "knowledge_import_batches"
    id = Column(Integer, primary_key=True)
    filename = Column(String(300))
    imported_by = Column(String(200))
    row_count = Column(Integer, default=0, nullable=False)
    column_mapping = Column(Text)
    created_at = Column(DateTime, server_default=func.now())


class TicketKnowledge(Base):
    """Searchable "how was this fixed before" corpus for AI Mode's
    similar-case search. Deliberately NOT a Ticket — imported legacy cases
    have no real workflow status/assignee/etc., so keeping them out of the
    `tickets` table means they can never leak into dashboards, reports, or
    IATF stats.

    `embedding` is a real pgvector column on Postgres (see `_EmbeddingType`
    above) — similar-case search ranks candidates in SQL via the `<=>`
    cosine-distance operator (`knowledge.py`), not by loading rows and
    ranking them in Python. AI Mode only runs on Postgres as of the
    2026-09-04 migration; see CLAUDE.md "AI Mode knowledge base".
    """
    __tablename__ = "ticket_knowledge"
    id = Column(Integer, primary_key=True)
    source = Column(String(20), nullable=False, index=True)  # KnowledgeSource
    source_ticket_id = Column(Integer, ForeignKey("tickets.id"), index=True)
    import_batch_id = Column(Integer, ForeignKey("knowledge_import_batches.id"), index=True)

    problem_text = Column(Text, nullable=False)
    solution_text = Column(Text, nullable=False)
    category = Column(String(20), index=True)
    department = Column(String(200))
    # Narrower than `category` (e.g. AssetType.PRINTER, not just "hardware")
    # -- the primary similar-case pre-filter/tiering signal (see knowledge.py
    # search_similar()). Only ever set from a real linked Asset.asset_type
    # (a controlled vocabulary), never parsed from free-typed device text,
    # so an equality match here is trustworthy. NULL for a row with no
    # linked asset (free-typed device name) or an Excel import row that
    # didn't map this column -- such rows just fall through to the
    # broader category/full-corpus search tiers instead of being lost.
    asset_type = Column(String(20), index=True)

    embedding_provider = Column(String(20))   # "gemini" / "openai" -- recorded per row
    embedding_model = Column(String(100))
    embedding_dim = Column(Integer)
    embedding = Column(_EmbeddingType)

    is_active = Column(Boolean, default=True, nullable=False, index=True)
    created_at = Column(DateTime, server_default=func.now(), index=True)


class TicketKnowledgeFeedback(Base):
    """One 👍/👎 per similar-case suggestion a technician actually looked at
    on ticket_detail.html's "แผงเคสที่คล้ายกัน" panel.

    Purely for a supervisor to review later (e.g. "% marked helpful" by
    similarity-score band on Settings → AI Mode) and adjust
    `knowledge._MIN_SIMILARITY_BY_TIER` by hand if real usage shows a
    tier's floor is off -- see CLAUDE.md's AI Mode feedback-loop plan.
    Deliberately NOT wired into any automatic threshold tuning.

    `similarity_score` is a snapshot of what was shown at the time (the
    same 0-100 percentage the panel displays, e.g. 62.3 -- not the raw
    0-1 cosine value), not a live join back to the knowledge row's
    current score -- re-indexing/re-embedding later would otherwise
    silently change what a past feedback row means.
    `viewing_ticket_id`/`knowledge_id` are nulled
    (never cascade-deleted) when the ticket/knowledge row they point at is
    purged, same "detach, don't destroy" precedent as
    `TicketKnowledge.source_ticket_id` -- see CLAUDE.md "Data purge".
    """
    __tablename__ = "ticket_knowledge_feedback"
    id = Column(Integer, primary_key=True)
    viewing_ticket_id = Column(Integer, ForeignKey("tickets.id"), index=True)
    knowledge_id = Column(Integer, ForeignKey("ticket_knowledge.id"), index=True)
    similarity_score = Column(Float, nullable=False)
    helpful = Column(Boolean, nullable=False)
    created_by = Column(String(200))
    created_at = Column(DateTime, server_default=func.now(), index=True)


class NotificationKind:
    """Outbox row kinds. The bot worker dispatches on this field."""
    TICKET_STATUS = "ticket_status"      # reporter or admin → status change
    TICKET_CREATED_ADMIN = "ticket_admin_created"  # broadcast to IT admins
    TICKET_ASSIGNED = "ticket_assigned"  # to the new assignee
    BELL_MIRROR = "bell_mirror"          # generic web-bell → Telegram mirror, see web_notify()
    ALL = (TICKET_STATUS, TICKET_CREATED_ADMIN, TICKET_ASSIGNED, BELL_MIRROR)


class WebNotificationKind:
    """Kinds for in-app notifications shown in the topbar bell."""
    TICKET_ASSIGNED = "ticket_assigned"   # งานถูกมอบหมายให้คุณ
    TICKET_STATUS = "ticket_status"       # งานที่คุณดูแลเปลี่ยนสถานะ
    TICKET_COMMENT = "ticket_comment"     # มีความเห็นใหม่บนใบงานของคุณ
    ASSET_PENDING = "asset_pending"       # อุปกรณ์ใหม่จาก Collector รออนุมัติ
    SYSTEM = "system"                     # account locked, security event ฯลฯ
    WARRANTY_EXPIRING = "warranty_expiring"   # ประกันใกล้หมดอายุ / หมดอายุแล้ว
    ANTIVIRUS_EXPIRING = "antivirus_expiring" # Antivirus ใกล้หมดอายุ / หมดอายุแล้ว
    ENDPOINT_BLOCKED = "endpoint_blocked"     # เครื่องพยายามติดตั้งโปรแกรมที่ถูกบล็อก
    # A Process Control disable-or-pause -> [installs happened] -> re-enable
    # cycle just completed on the dashboard (see CLAUDE.md "Endpoint Control"
    # Phase 3, redesigned) -- carries the Pause Review diff, not a per-block
    # stream. Distinct from ENDPOINT_BLOCKED (a single blocked attempt).
    ENDPOINT_INSTALL_ACTIVITY = "endpoint_install_activity"
    ALL = (TICKET_ASSIGNED, TICKET_STATUS, TICKET_COMMENT, ASSET_PENDING, SYSTEM,
           WARRANTY_EXPIRING, ANTIVIRUS_EXPIRING, ENDPOINT_BLOCKED,
           ENDPOINT_INSTALL_ACTIVITY)


class Notification(Base):
    """Per-user in-app notification. Lives in the topbar bell dropdown
    and the /notifications page. Distinct from NotificationOutbox which
    is the queue for Telegram messages going out to employees.
    """
    __tablename__ = "notifications"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    kind = Column(String(30), nullable=False)
    title = Column(String(200), nullable=False)
    body = Column(Text)
    # Where clicking the notification should take the user. NULL = no link.
    link = Column(String(300))
    # NULL = unread. Stamping it marks as read. Indexed for the "unread
    # count" badge query on every authenticated request.
    read_at = Column(DateTime, index=True)
    created_at = Column(DateTime, server_default=func.now(), index=True)

    user = relationship("User")


class NotificationOutbox(Base):
    """Append-only queue of Telegram notifications.

    Decouples the web action (status change, ticket creation) from the
    bot's send loop -- the web request returns immediately even if Telegram
    is unreachable; the worker drains the queue at its own pace and
    retries on failure. Rows with sent_at IS NOT NULL are kept for audit
    (and can be archived).

    `payload` is freeform JSON-encoded text the worker can use to render
    the message (e.g. ticket code, new status, asset label). Anything the
    worker can recompute from `ticket_id` doesn't need to be stored.
    """
    __tablename__ = "notification_outbox"
    id = Column(Integer, primary_key=True)
    kind = Column(String(30), nullable=False)
    chat_id = Column(String(50), nullable=False, index=True)
    ticket_id = Column(Integer, ForeignKey("tickets.id"), index=True)
    payload = Column(Text)                              # JSON-encoded extras
    created_at = Column(DateTime, server_default=func.now(), index=True)
    sent_at = Column(DateTime, index=True)              # NULL until delivered
    attempts = Column(Integer, default=0, nullable=False)
    last_error = Column(Text)


class EndpointLogExportStatus:
    PENDING = "pending"
    DONE = "done"
    FAILED = "failed"
    ALL = (PENDING, DONE, FAILED)


class EndpointLogExport(Base):
    """One row per Manager-requested pull of an endpoint's detailed
    activity log (see CLAUDE.md "Endpoint Control"). Every pull fetches
    the full requested range fresh from the device -- never incremental --
    and the result is a CSV stored right here as a DB blob with an
    expiry, not a file on the app container's disk (no persistent volume;
    wiped on every `docker compose up -d --build app`). Re-requesting
    after expiry just regenerates it from the device -- this table is a
    disposable cache, not the source of truth (that stays on the device,
    bounded by its own local retention).
    """
    __tablename__ = "endpoint_log_exports"
    id = Column(Integer, primary_key=True)
    asset_id = Column(Integer, ForeignKey("assets.id"), nullable=False, index=True)
    requested_by_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    date_from = Column(Date, nullable=False)
    date_to = Column(Date, nullable=False)
    status = Column(String(20), default=EndpointLogExportStatus.PENDING, nullable=False, index=True)
    csv_data = Column(_BigBinary)
    error = Column(Text)
    requested_at = Column(DateTime, server_default=func.now())
    completed_at = Column(DateTime)
    # NULL until completed -- indexed so the daily cleanup pass (see
    # endpoint_control.cleanup_expired_exports) can find expired rows cheaply.
    expires_at = Column(DateTime, index=True)

    asset = relationship("Asset")
    requested_by = relationship("User")


class EndpointDeviceStatus(Base):
    """Last-seen audit trail for a device's `/api/endpoint/ws` connection
    -- see CLAUDE.md "Endpoint Control". "Online" itself is the live
    websocket registry (`endpoint_control.is_connected()`), not this row;
    `last_seen_at` is kept alongside it as a passive record of when the
    device last actually connected. A separate one-row-per-asset table
    rather than new columns on `Asset` specifically so it needs no
    `ALTER TABLE` on an existing deployment for the original column --
    `create_all()` makes this table for free (though `process_control_enabled`,
    added later, does need one -- see the DB migration note next to it).

    `process_control_enabled` is a **read-only status report**, not a
    remote control -- the device's own local dashboard is still the sole
    place enforcement is actually turned on/off (Phase 3's local-primary
    pivot); this column only lets a Manager *see* which devices currently
    have it on, for pilot-vs-fleet visibility. `None` means "never
    reported" (a device that hasn't sent a `status` message yet, e.g. one
    running an older build of the dashboard, or one that just connected
    for the first time before its first status push arrives).
    """
    __tablename__ = "endpoint_device_status"
    asset_id = Column(Integer, ForeignKey("assets.id"), primary_key=True)
    last_seen_at = Column(DateTime, index=True)
    process_control_enabled = Column(Boolean, nullable=True)

    asset = relationship("Asset")


class ApiToken(Base):
    """Long-lived Bearer token tied to a User row.

    Phase B: the PowerShell `.exe` collector logs in with username+password
    once, receives a token, caches it in `%LOCALAPPDATA%`, and sends it as
    `Authorization: Bearer <token>` on every subsequent /exec call. When
    IT leaves the company → User.is_active=False → their cached token
    stops working (via the active-user check in the middleware).

    Only the sha256 hash is stored — leaking the DB doesn't leak live
    tokens. `label` is a human-readable marker (hostname, USB stick id)
    so admin can revoke a specific device from the staff page later.
    """
    __tablename__ = "api_tokens"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    token_hash = Column(String(128), unique=True, nullable=False, index=True)
    label = Column(String(120))                  # hostname / device tag
    last_used_at = Column(DateTime)
    last_used_ip = Column(String(45))
    expires_at = Column(DateTime, index=True)    # NULL = never expires
    revoked_at = Column(DateTime)                # set when user logs out / admin revokes
    created_at = Column(DateTime, server_default=func.now())

    user = relationship("User")


# --- Web/portable-exe authentication ---------------------------------------
class UserRole:
    SUPERVISOR = "supervisor"   # หัวหน้า — can reassign work to anyone
    ADMIN = "admin"             # แอดมิน — handles tickets
    # Password-login alternative to the QR "Smart Login" employee flow (see
    # web.py's _grant_staff_session()) -- same restricted single-page
    # session, just for an employee who has real login credentials instead
    # of scanning a QR code. Deliberately excluded from ALL: a staff account
    # is never eligible for ticket assignment/workload/the assignee picker,
    # only ALL (real IT staff) feeds those queries.
    STAFF = "staff"
    ALL = (SUPERVISOR, ADMIN)
    # Every role a UI role-picker may offer (adding STAFF here, not to ALL,
    # keeps every assignment/eligibility query below untouched).
    SELECTABLE = (SUPERVISOR, ADMIN, STAFF)
    LABELS = {SUPERVISOR: "Manager", ADMIN: "Admin", STAFF: "Staff"}


# Tunables for the failed-login lockout policy.
MAX_FAILED_ATTEMPTS = 5
MIN_PASSWORD_LENGTH = 6


class User(Base):
    """Single identity store. The same row is:
      * the login for the web dashboard (username + bcrypt password)
      * the login for the portable .exe (Phase B — same credentials)
      * the IT person who gets assigned tickets (role + is_available)
      * the Telegram recipient when notifications go out
        (telegram_chat_id).
    """
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    username = Column(String(100), unique=True, nullable=False, index=True)
    password_hash = Column(String(200), nullable=False)
    full_name = Column(String(200))
    role = Column(String(20), default=UserRole.ADMIN, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    # is_locked = admin-set permanent lock; locked_until = time-based
    # auto-lockout from failed attempts (cleared by passing the window).
    # Either being truthy blocks login.
    is_locked = Column(Boolean, default=False, nullable=False)
    locked_until = Column(DateTime, index=True)
    must_change_password = Column(Boolean, default=False, nullable=False)
    failed_attempts = Column(Integer, default=0, nullable=False)
    last_login_at = Column(DateTime)
    # TOTP (Google Authenticator etc.). totp_secret is set during the setup
    # wizard but totp_enabled stays False until the user proves they can
    # produce a valid 6-digit code. Login requires the code only when
    # totp_enabled is True. Per spec: TOTP is web-only — never enforced on
    # the .exe collector path (Phase B).
    totp_secret = Column(String(64))
    totp_enabled = Column(Boolean, default=False, nullable=False)
    # Staff/assignee fields (folded in from the old Staff table):
    telegram_chat_id = Column(String(50), unique=True)
    is_available = Column(Boolean, default=True, nullable=False)
    # Opt-in mirror of this user's own web bell notifications (ticket
    # assigned/status, asset pending, warranty/AV expiring, ...) to
    # Telegram -- see NotificationKind.BELL_MIRROR. Independent of the
    # employee-facing ticket-status pushes (enqueue_status_notification)
    # and the always-on new-ticket admin pings (_enqueue_new_ticket_admin_pings),
    # neither of which this flag gates. Defaults True so a freshly created
    # account behaves like every account did before this flag existed.
    notify_telegram = Column(Boolean, default=True, nullable=False)
    # Contact email + opt-in email mirror of this user's own web bell
    # notifications (same event set as notify_telegram, see web_notify).
    # notify_email defaults False and can only be turned on when `email` is
    # set -- unlike Telegram there's no address until an admin types one in.
    email = Column(String(200))
    notify_email = Column(Boolean, default=False, nullable=False)
    # Only meaningful when role == STAFF -- links this restricted,
    # ticket-only login to the Employee identity ticket_new should file
    # under (see _grant_staff_session() in web.py, which reuses the exact
    # same employee_session flow the QR "Smart Login" already grants).
    employee_id = Column(Integer, ForeignKey("employees.id"))
    # Uploaded signature image (for the F-IT-01 print) -- stored as raw
    # bytes in the DB rather than on disk, since app containers have no
    # persistent volume for arbitrary uploads (only ../docs is mounted,
    # read-only) and this table is already covered by the mysqldump backup.
    signature = Column(_BigBinary)
    signature_mime = Column(String(30))
    # Broadens two supervisor-only actions to a specific non-supervisor
    # admin without making them a supervisor outright -- see CLAUDE.md
    # "Ticket transfer + timeline-visibility permissions". A supervisor
    # always has both regardless of either flag's value.
    can_transfer_tickets = Column(Boolean, default=False, nullable=False)
    # Must default True -- every admin already sees the "ประวัติ" timeline
    # card today with zero restriction, so a False default would silently
    # hide it from every existing account the moment this ships. The
    # checkbox exists to let a supervisor *remove* it later, not to make
    # everyone re-opt-in.
    can_view_timeline = Column(Boolean, default=True, nullable=False)
    # Opens the /remote-support page (one-click RustDesk into any machine with the shared
    # permanent password), so it is opt-in per account; a supervisor always has it.
    can_remote_support = Column(Boolean, default=False, server_default="0", nullable=False)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    tickets = relationship("Ticket", back_populates="assignee",
                            foreign_keys="Ticket.assigned_user_id")


class AuthAttempt(Base):
    """Append-only log of every login attempt (web + Phase-B .exe later).

    Captured even when the username is invalid -- the row is the only
    place an admin can spot a brute-force burst. Keep the username string
    even if it doesn't match any User row.

    Rows can be pruned periodically (we expose the last 200 in Settings).
    """
    __tablename__ = "auth_attempts"
    id = Column(Integer, primary_key=True)
    username = Column(String(100), index=True)
    ip = Column(String(64))
    user_agent = Column(String(300))
    success = Column(Boolean, default=False, nullable=False, index=True)
    reason = Column(String(60))           # 'wrong_credentials' / 'locked' / 'totp_failed' / 'ok'
    created_at = Column(DateTime, server_default=func.now(), index=True)


class PasswordResetToken(Base):
    """Single-use token mailed to a user who clicked 'forgot password'.

    The token is base64-url random (32 bytes). We never store the raw
    token; we keep its SHA-256 hash so a DB leak doesn't grant resets.
    expires_at = creation + reset_token_minutes (default 1h). One use:
    after a successful reset, used_at is stamped.
    """
    __tablename__ = "password_reset_tokens"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    token_hash = Column(String(64), nullable=False, unique=True, index=True)
    expires_at = Column(DateTime, nullable=False, index=True)
    used_at = Column(DateTime)
    created_at = Column(DateTime, server_default=func.now())

    user = relationship("User")


class TotpRecoveryCode(Base):
    """One single-use backup code per row. A full set (10) is issued the
    moment a user turns on TOTP (see `totp_setup_submit()`), shown to them
    exactly once, and usable as a substitute for a live 6-digit code on
    `/totp-challenge` if they ever lose their authenticator device --
    without needing an admin to disable 2FA for them first. Regenerating
    (self-service, password re-auth) deletes every prior row for that user
    and issues a fresh set, same "old values die immediately" precedent as
    the Endpoint Smart Guard Api Key. Same "never store the raw value,
    only its hash" precedent as `PasswordResetToken`.
    """
    __tablename__ = "totp_recovery_codes"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    code_hash = Column(String(64), nullable=False, unique=True, index=True)
    used_at = Column(DateTime)
    created_at = Column(DateTime, server_default=func.now())


class LoginQrToken(Base):
    """Short-lived, single-use token for the "Smart Login" QR flow.

    The QR code encodes a Telegram deep-link (t.me/<bot>?start=<raw
    token>) rather than any identity directly -- scanning it opens
    Telegram and sends `/start <token>` to our own bot, which resolves
    the *scanning device's* chat_id and stamps it here. The browser tab
    that generated the QR polls `/login-qr/status` and picks up the
    result. Same "never store the raw value" precedent as
    PasswordResetToken. Employee-only by design (see CLAUDE.md
    "Employee self-service login (QR)") -- a chat_id that resolves to a
    User (admin/supervisor) is deliberately NOT logged in this way, so
    admin access always still requires password + 2FA.
    """
    __tablename__ = "login_qr_tokens"
    id = Column(Integer, primary_key=True)
    token_hash = Column(String(64), nullable=False, unique=True, index=True)
    expires_at = Column(DateTime, nullable=False, index=True)
    confirmed_at = Column(DateTime)
    confirmed_chat_id = Column(String(50))
    consumed_at = Column(DateTime)
    created_at = Column(DateTime, server_default=func.now())
