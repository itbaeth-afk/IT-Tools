"""Telegram bot worker (Phase 3).

Runs in a daemon thread started from main.py's lifespan when
TELEGRAM_BOT_TOKEN is configured. Uses long-polling (no inbound port, no
webhook -- happy with TrueNAS behind NAT) and the stdlib `urllib` so we
don't add another dependency.

Two duties:
  1. Drive inbound conversations -- /start, /status, /new (topic-only
     submission with inline asset picker), and the drill-in / continue /
     end flow per the spec.
  2. Drain `NotificationOutbox` -- web-side actions (status change,
     assignment) queue rows; this loop sends them and marks sent_at.
     Web requests never block on Telegram I/O.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import func

from . import assignment as asn
from .assignment import web_notify
from .auth import confirm_login_qr_token
from .database import SessionLocal
from .models import (
    Asset,
    Employee,
    EventType,
    NotificationKind,
    NotificationOutbox,
    Priority,
    Ticket,
    TicketCategory,
    TicketStatus,
    User,
    UserRole,
    WebNotificationKind,
)
from .util import gen_ticket_code


# Thai labels for the 4 F-IT-01 categories — used in both the
# /new buttons and the confirmation message.
CATEGORY_LABEL = {
    TicketCategory.NETWORK:  "Internet หรือ Network down",
    TicketCategory.HARDWARE: "คอมพิวเตอร์และอุปกรณ์ต่อพ่วง",
    TicketCategory.SOFTWARE: "โปรแกรมต่างๆ (Software)",
    TicketCategory.OTHER:    "อื่น ๆ",
}

log = logging.getLogger("telegram_bot")

API_BASE = "https://api.telegram.org/bot{token}"

STATUS_EMOJI = {"stalled": "⏸", "working": "🔧", "done": "✅"}
STATUS_LABEL = {"stalled": "งานค้าง", "working": "กำลังดำเนินการ", "done": "เสร็จแล้ว"}

# Per-chat ephemeral state for multi-step text-reply flows.
_chat_state: dict[str, dict] = {}

# Tracks expiry timestamp for every active inline keyboard.
# Key = "chat_id:message_id", value = unix timestamp when buttons expire.
_KB_TTL = 300  # 5 minutes
_kb_expires: dict[str, float] = {}


def _kb_key(chat_id, message_id) -> str:
    return f"{chat_id}:{message_id}"


def _set_kb_expiry(chat_id, message_id):
    key = _kb_key(chat_id, message_id)
    _kb_expires[key] = time.time() + _KB_TTL
    # Cap dict size to avoid unbounded growth on long-running servers
    if len(_kb_expires) > 2000:
        cutoff = time.time()
        stale = [k for k, v in _kb_expires.items() if v < cutoff]
        for k in stale:
            _kb_expires.pop(k, None)


def _clear_kb_expiry(chat_id, message_id):
    _kb_expires.pop(_kb_key(chat_id, message_id), None)


# === Telegram HTTP helpers ==================================================
def _call(token: str, method: str, *, http_timeout: float = 30.0, **params) -> dict:
    """Synchronous Bot API call. Returns the parsed JSON envelope; never raises.

    `http_timeout` is the urlopen-level timeout (HTTP socket). The Telegram
    long-poll parameter is also named "timeout" -- callers pass it via
    **params, which used to collide with our kwarg and raise TypeError
    inside the polling loop (bot silently stopped processing messages)."""
    url = API_BASE.format(token=token) + "/" + method
    data = json.dumps(params, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    try:
        with urllib.request.urlopen(req, timeout=http_timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        log.warning("telegram %s -> %s %s", method, e.code, body[:200])
        return {"ok": False, "description": f"{e.code}: {body[:200]}"}
    except Exception as e:
        log.warning("telegram %s failed: %s", method, e)
        return {"ok": False, "description": str(e)}


def send(token, chat_id, text, *, reply_markup=None):
    p = {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
         "disable_web_page_preview": True}
    if reply_markup is not None:
        p["reply_markup"] = reply_markup
    result = _call(token, "sendMessage", **p)
    if reply_markup and reply_markup.get("inline_keyboard"):
        mid = (result.get("result") or {}).get("message_id")
        if mid:
            _set_kb_expiry(chat_id, mid)
    return result


def edit(token, chat_id, message_id, text, *, reply_markup=None):
    p = {"chat_id": chat_id, "message_id": message_id, "text": text,
         "parse_mode": "HTML", "disable_web_page_preview": True}
    if reply_markup is not None:
        p["reply_markup"] = reply_markup
    result = _call(token, "editMessageText", **p)
    if reply_markup and reply_markup.get("inline_keyboard"):
        _set_kb_expiry(chat_id, message_id)
    else:
        _clear_kb_expiry(chat_id, message_id)
    return result


def ack(token, callback_query_id, text=None):
    p = {"callback_query_id": callback_query_id}
    if text:
        p["text"] = text
    return _call(token, "answerCallbackQuery", **p)


# === Inline keyboard builders ===============================================
def kb_continue_or_end():
    return {"inline_keyboard": [[
        {"text": "🔙 ดูใบงานอื่น", "callback_data": "list"},
        {"text": "❌ จบการสนทนา", "callback_data": "end"},
    ]]}


def kb_ticket_actions(ticket_id: int):
    return {"inline_keyboard": [
        [{"text": "📜 ดูประวัติทั้งหมด", "callback_data": f"history:{ticket_id}"}],
        [{"text": "🔙 ดูใบงานอื่น", "callback_data": "list"},
         {"text": "❌ จบการสนทนา", "callback_data": "end"}],
    ]}


def kb_cancel():
    return {"inline_keyboard": [[{"text": "❌ ยกเลิก", "callback_data": "end"}]]}


# === Helpers ================================================================
def _employee_for_chat(db, chat_id: str) -> Employee | None:
    return (db.query(Employee)
            .filter(Employee.telegram_chat_id == chat_id)
            .first())


def _asset_label(a: Asset) -> str:
    parts = [a.label]
    bm = " ".join(p for p in (a.brand, a.model) if p)
    if bm:
        parts.append(f"({bm})")
    return " ".join(parts)


def _format_ticket(t: Ticket) -> str:
    lines = [
        f"📋 <b>{t.code}</b>",
        f"{STATUS_EMOJI.get(t.status, '•')} <b>{STATUS_LABEL.get(t.status, t.status)}</b>",
        "",
        f"<b>เรื่อง:</b> {t.title}",
    ]
    if t.asset:
        lines.append(f"<b>อุปกรณ์:</b> {_asset_label(t.asset)}")
    if t.priority:
        lines.append(f"<b>ความสำคัญ:</b> {_prio_display(t.priority)}")
    if t.assignee:
        who = t.assignee.full_name or t.assignee.username
        lines.append(f"<b>ผู้รับผิดชอบ:</b> {who}")
    if t.resolution:
        lines.append("")
        lines.append(f"<b>การแก้ไข:</b> {t.resolution}")
    if t.created_at:
        lines.append("")
        lines.append(
            f"<i>แจ้งเมื่อ {t.created_at.strftime('%Y-%m-%d %H:%M')}</i>"
        )
    return "\n".join(lines)


def _truncate(s: str, n: int = 30) -> str:
    return s if len(s) <= n else s[: n - 1] + "…"


# === Command handlers =======================================================
def handle_start(token, chat_id):
    """First contact. Email registration was removed -- the source of truth
    for linking Telegram ⇄ Employee is now the Telegram ID field in the
    Collector form (employee types it, Collector ships it on Send, backend
    upserts Employee.telegram_chat_id). The bot just verifies the link
    exists and surfaces the chat_id when it doesn't.
    """
    with SessionLocal() as db:
        emp = _employee_for_chat(db, chat_id)
        if emp:
            send(token, chat_id, (
                f"สวัสดีคุณ <b>{emp.name}</b> 👋\n"
                "ระบบจดจำท่านได้แล้ว — พิมพ์ /help เพื่อดูคำสั่งทั้งหมด"
            ))
            return
    # Clear any stale state so unregistered users don't get stuck mid-flow.
    _chat_state.pop(chat_id, None)
    send(token, chat_id, (
        "🛠 <b>IT-Tools Bot</b>\n\n"
        "ยังไม่ได้ลงทะเบียน — มี 2 วิธีให้ผูกบัญชี:\n\n"
        "<b>วิธีที่ 1</b> (แนะนำ): เปิดโปรแกรมเก็บข้อมูลของ IT\n"
        f"  → ใส่ <b>Telegram ID: <code>{chat_id}</code></b>\n"
        "  → กรอกข้อมูลให้ครบ → กดส่งข้อมูล\n\n"
        "<b>วิธีที่ 2</b>: แจ้งเจ้าหน้าที่ IT พร้อมเลขนี้:\n"
        f"  <code>{chat_id}</code>\n"
        "  (แอดมินจะดำเนินการให้)\n\n"
        "หลังผูกแล้ว พิมพ์ /start อีกครั้งเพื่อยืนยัน"
    ))


def handle_start_with_token(token, chat_id, qr_token):
    """Deep-link payload from the web "Smart Login" QR page
    (t.me/<bot>?start=<qr_token>) -- Telegram appends the payload as a
    plain argument to /start. Confirms the *scanning device's* chat_id
    against the pending LoginQrToken row so the waiting browser tab can
    pick it up via /login-qr/status polling. See CLAUDE.md "Employee
    self-service login (QR)"."""
    with SessionLocal() as db:
        ok = confirm_login_qr_token(db, qr_token, chat_id)
        db.commit()
    if ok:
        send(token, chat_id, "✅ ยืนยันตัวตนสำเร็จ — กลับไปที่หน้าเว็บที่เปิดไว้ได้เลย")
    else:
        send(token, chat_id,
             "⚠️ ลิงก์นี้หมดอายุหรือถูกใช้ไปแล้ว กรุณากลับไปสแกน QR ใหม่จากหน้าเว็บ")


def handle_register_email(token, chat_id, text):
    email = text.strip().lower()
    if "@" not in email:
        send(token, chat_id, "รูปแบบอีเมลไม่ถูกต้อง กรุณาส่งใหม่อีกครั้ง")
        return
    with SessionLocal() as db:
        emp = (db.query(Employee)
               .filter(func.lower(Employee.email) == email)
               .first())
        if not emp:
            send(token, chat_id, (
                "❌ ไม่พบอีเมลนี้ในระบบ\n"
                "กรุณาตรวจสอบกับเจ้าหน้าที่ IT หรือพิมพ์อีเมลใหม่"
            ))
            return
        if emp.telegram_chat_id and emp.telegram_chat_id != chat_id:
            send(token, chat_id, (
                "❌ อีเมลนี้ถูกใช้กับ Telegram อื่นแล้ว\n"
                "กรุณาติดต่อเจ้าหน้าที่ IT"
            ))
            return
        emp.telegram_chat_id = chat_id
        db.commit()
    _chat_state.pop(chat_id, None)
    send(token, chat_id, (
        f"✅ เชื่อมต่อสำเร็จ\nสวัสดีคุณ <b>{emp.name}</b>\n\n"
        "พิมพ์ <b>/new</b> เพื่อแจ้งซ่อม หรือ <b>/status</b> เพื่อดูใบงานเดิม"
    ))


def handle_help(token, chat_id):
    send(token, chat_id, (
        "<b>คำสั่งที่ใช้ได้</b>\n"
        "/new — แจ้งซ่อมใหม่\n"
        "/status — ดูใบงานที่เคยแจ้ง\n"
        "/me — ข้อมูลการลงทะเบียน + Telegram ID\n"
        "/myid — แสดง Telegram ID ของคุณอย่างเดียว\n"
        "/help — แสดงข้อความนี้"
    ))


def handle_me(token, chat_id):
    with SessionLocal() as db:
        emp = _employee_for_chat(db, chat_id)
        if not emp:
            # Even unregistered users see their chat_id — so they can paste it
            # into the collector / give to IT to be linked manually.
            send(token, chat_id, (
                "ยังไม่ได้ลงทะเบียน พิมพ์ /start เพื่อเริ่มต้น\n\n"
                f"<b>Telegram ID</b> ของคุณ: <code>{chat_id}</code>\n"
                "(ใช้สำหรับเชื่อมต่อบัญชีในโปรแกรมเก็บข้อมูล)"
            ))
            return
        n_assets = len(emp.assets or [])
    send(token, chat_id, (
        f"👤 <b>{emp.name}</b>\n"
        f"แผนก: {emp.department or '-'}\n"
        f"อีเมล: {emp.email or '-'}\n"
        f"<b>Telegram ID</b>: <code>{chat_id}</code>\n"
        f"อุปกรณ์ที่ครอบครอง: {n_assets} เครื่อง"
    ))


def handle_myid(token, chat_id):
    """Quick command — returns just the Telegram chat ID. The user can
    forward this to IT or paste into the collector's Telegram ID field."""
    send(token, chat_id, (
        f"<b>Telegram ID</b>: <code>{chat_id}</code>\n"
        "(แตะเพื่อคัดลอก สำหรับใช้ในโปรแกรมเก็บข้อมูล)"
    ))


def handle_status(token, chat_id, message_id=None):
    with SessionLocal() as db:
        emp = _employee_for_chat(db, chat_id)
        if not emp:
            send(token, chat_id, "ยังไม่ได้ลงทะเบียน พิมพ์ /start เพื่อเริ่มต้น")
            return
        tickets = (db.query(Ticket)
                   .filter(Ticket.employee_id == emp.id)
                   .order_by(Ticket.created_at.desc())
                   .limit(20).all())
        if not tickets:
            msg = "คุณยังไม่เคยแจ้งซ่อม\nพิมพ์ /new เพื่อแจ้งใบแรก"
            (edit(token, chat_id, message_id, msg)
             if message_id else send(token, chat_id, msg))
            return
        rows = []
        for t in tickets:
            label = (f"{STATUS_EMOJI.get(t.status, '•')} "
                     f"{t.code} · {_truncate(t.title)}")
            rows.append([{"text": label, "callback_data": f"view:{t.id}"}])
        rows.append([{"text": "❌ ปิด", "callback_data": "end"}])
        msg = "📋 <b>ใบงานของคุณ</b> (เลือกดูรายละเอียด)"
        kb = {"inline_keyboard": rows}
        (edit(token, chat_id, message_id, msg, reply_markup=kb)
         if message_id else send(token, chat_id, msg, reply_markup=kb))


# === /new flow ==============================================================
# F-IT-01-shaped 3-step submission:
#   1) category — pick one of 4 (Internet / Hardware / Software / Other)
#   2) asset    — pick from user's registered assets (or "ไม่ระบุ")
#   3) detail   — type a description (or skip)
#
# State is kept in _chat_state per chat_id. The text-message handler
# picks up the description when state["step"] == "description".

def _start_new_ticket(token, chat_id, message_id=None):
    with SessionLocal() as db:
        emp = _employee_for_chat(db, chat_id)
        if not emp:
            send(token, chat_id, "ยังไม่ได้ลงทะเบียน พิมพ์ /start")
            return
    # Clear any half-finished submission state
    _chat_state.pop(chat_id, None)
    rows = [[{"text": CATEGORY_LABEL[c], "callback_data": f"cat:{c}"}]
            for c in TicketCategory.ALL]
    rows.append([{"text": "❌ ยกเลิก", "callback_data": "end"}])
    msg = "เลือก<b>ลักษณะปัญหา</b>:"
    kb = {"inline_keyboard": rows}
    (edit(token, chat_id, message_id, msg, reply_markup=kb)
     if message_id else send(token, chat_id, msg, reply_markup=kb))


def _pick_asset(token, chat_id, message_id, category: str):
    if category not in TicketCategory.ALL:
        return
    with SessionLocal() as db:
        emp = _employee_for_chat(db, chat_id)
        if not emp:
            return
        assets = list(emp.assets or [])
    rows = [[{"text": _truncate(_asset_label(a), 40),
              "callback_data": f"asset:{category}:{a.id}"}]
            for a in assets]
    rows.append([{"text": "✏️ พิมพ์ชื่ออุปกรณ์เอง",
                  "callback_data": f"asset:{category}:manual"}])
    rows.append([{"text": "🔧 ไม่ระบุอุปกรณ์",
                  "callback_data": f"asset:{category}:0"}])
    rows.append([{"text": "❌ ยกเลิก", "callback_data": "end"}])
    edit(token, chat_id, message_id,
         f"ลักษณะปัญหา: <b>{CATEGORY_LABEL[category]}</b>\n\n"
         f"เลือก<b>อุปกรณ์ที่มีปัญหา</b>:",
         reply_markup={"inline_keyboard": rows})


def _ask_device_name(token, chat_id, message_id, category: str):
    """User chose to type a device name manually."""
    _chat_state[chat_id] = {
        "flow": "new_ticket",
        "step": "device_name",
        "category": category,
        "message_id": message_id,
    }
    edit(token, chat_id, message_id,
         f"ลักษณะปัญหา: <b>{CATEGORY_LABEL[category]}</b>\n\n"
         f"<b>พิมพ์ชื่ออุปกรณ์</b> ในข้อความถัดไป\n"
         f"(เช่น คอมพิวเตอร์โต๊ะ Dell, เครื่องพิมพ์ ชั้น 2)",
         reply_markup={"inline_keyboard": [
             [{"text": "❌ ยกเลิก", "callback_data": "end"}],
         ]})


def _pick_priority(token, chat_id, message_id, category: str, asset_id: int):
    """Step 3 of /new: ask urgency. Maps to Ticket.priority."""
    if category not in TicketCategory.ALL:
        return
    rows = [
        [{"text": "🟡 ต่ำ",
          "callback_data": f"prio:{category}:{asset_id or 0}:low"}],
        [{"text": "🟢 ปกติ",
          "callback_data": f"prio:{category}:{asset_id or 0}:normal"}],
        [{"text": "🔴 ด่วน",
          "callback_data": f"prio:{category}:{asset_id or 0}:high"}],
        [{"text": "❌ ยกเลิก", "callback_data": "end"}],
    ]
    edit(token, chat_id, message_id,
         f"ลักษณะปัญหา: <b>{CATEGORY_LABEL[category]}</b>\n\n"
         f"เลือก<b>ความจำเป็น</b>:\n"
         f"<i>ต่ำ</i> — ไม่รีบ ทำเมื่อมีเวลา\n"
         f"<i>ปกติ</i> — รอรับงานตามลำดับ\n"
         f"<i>ด่วน</i> — ต้องการให้แก้ไขเร่งด่วน",
         reply_markup={"inline_keyboard": rows})


_PRIO_EMOJI = {Priority.LOW: "🟡", Priority.NORMAL: "🟢", Priority.HIGH: "🔴"}


def _prio_display(priority: str) -> str:
    return f"{_PRIO_EMOJI.get(priority, '🟢')} {Priority.LABELS.get(priority, priority)}"


# Minimum description length, mirrors ticket_new_submit()'s server-side
# check in routers/web.py so the bot and the web form hold reporters to
# the same bar.
_MIN_DESCRIPTION_LEN = 10


# Due-date picker for "ด่วน" priority is button-driven (day range → day →
# month), not typed free text -- typing "วว/ดด/ปปปป" was error-prone (wrong
# separators, 2-digit years parsed as literal year 69 AD, Buddhist-era years
# typed straight into a Gregorian parser). Year is never asked -- it's always
# implicit (this year, or next year if that day/month already passed).
_DAY_RANGES = [(1, 10), (11, 20), (21, 31)]
_THAI_MONTHS = ["", "ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.",
                "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]


def _buddhist_date(d_str: str) -> str:
    """dd/mm/yyyy (Gregorian, the format stored/parsed everywhere else in
    this flow) -> the same date shown with the Buddhist year, since Thai
    reporters read dates in พ.ศ., not ค.ศ."""
    dd, mm, yyyy = d_str.split("/")
    return f"{dd}/{mm}/{int(yyyy) + 543}"


_THAI_TZ = timezone(timedelta(hours=7))


def _thai_today() -> date:
    """Today's date in Thailand (UTC+7, no DST). The container clock runs in
    UTC, so a plain date.today() gives yesterday's date before 07:00 Thai time."""
    return datetime.now(_THAI_TZ).date()


def _resolve_due_date(day: int, month: int) -> date | None:
    """Builds the deadline from a picked day/month with an implicit year --
    this year, or next year if that day/month has already passed this year.
    Returns None for a day that doesn't exist in that month (e.g. 31 Feb),
    including after the next-year rollover (e.g. 29 Feb on a non-leap year)."""
    today = _thai_today()
    try:
        d = date(today.year, month, day)
    except ValueError:
        return None
    if d < today:
        try:
            d = date(today.year + 1, month, day)
        except ValueError:
            return None
    return d if d >= today else None


def _ask_due_date_range(token, chat_id, message_id, category: str,
                        asset_id: int, asset_note: str | None = None,
                        error: str | None = None):
    """Step 1 of the due-date picker for "ด่วน" priority -- pick a day
    range, then a day (_ask_due_date_day), then a month
    (_ask_due_date_month). Mandatory, no skip -- a "ด่วน" ticket with no
    deadline defeats the point of asking."""
    _chat_state[chat_id] = {
        "flow": "new_ticket",
        "step": "due_range",
        "category": category,
        "asset_id": asset_id or 0,
        "asset_note": asset_note,
        "priority": "high",
        "message_id": message_id,
    }
    rows = [[{"text": f"{a}-{b}", "callback_data": f"duer:{i}"}]
            for i, (a, b) in enumerate(_DAY_RANGES)]
    rows.append([{"text": "❌ ยกเลิก", "callback_data": "end"}])
    prefix = f"⚠️ {error}\n\n" if error else ""
    edit(token, chat_id, message_id,
         f"{prefix}"
         f"ลักษณะปัญหา: <b>{CATEGORY_LABEL[category]}</b>\n"
         f"ความจำเป็น: <b>{_prio_display(Priority.HIGH)}</b>\n\n"
         f"<b>กำหนดเสร็จ</b> — กรุณาเลือกช่วงวันที่",
         reply_markup={"inline_keyboard": rows})


def _ask_due_date_day(token, chat_id, message_id, category: str,
                      asset_id: int, range_idx: int,
                      asset_note: str | None = None):
    """Step 2 of the due-date picker -- pick the exact day within the
    range chosen in step 1."""
    lo, hi = _DAY_RANGES[range_idx]
    _chat_state[chat_id] = {
        "flow": "new_ticket",
        "step": "due_day",
        "category": category,
        "asset_id": asset_id or 0,
        "asset_note": asset_note,
        "priority": "high",
        "message_id": message_id,
    }
    days = list(range(lo, hi + 1))
    rows = [[{"text": str(d), "callback_data": f"dued:{d}"}
              for d in days[i:i + 5]]
            for i in range(0, len(days), 5)]
    rows.append([{"text": "❌ ยกเลิก", "callback_data": "end"}])
    edit(token, chat_id, message_id,
         f"ลักษณะปัญหา: <b>{CATEGORY_LABEL[category]}</b>\n"
         f"ความจำเป็น: <b>{_prio_display(Priority.HIGH)}</b>\n\n"
         f"<b>กำหนดเสร็จ</b> — กรุณาเลือกวันที่",
         reply_markup={"inline_keyboard": rows})


def _ask_due_date_month(token, chat_id, message_id, category: str,
                        asset_id: int, day: int,
                        asset_note: str | None = None):
    """Step 3 of the due-date picker -- pick the month. Year is never
    asked (see _resolve_due_date); once picked, the flow goes straight
    into the description step.

    Only offers months where `day` actually falls on or after today --
    a real production report: showing the full Jan-Dec grid regardless of
    the current date let a reporter pick an already-passed month (e.g.
    picking "ม.ค." in September), which _resolve_due_date's own rollover
    logic then silently resolved to NEXT YEAR's January -- a "ด่วน" ticket
    meant to be urgent ending up with a deadline ~4 months away with no
    indication that happened.

    Restricted to the CURRENT YEAR only (current month through December),
    not a 12-month rolling window that wraps into next year (fixed
    2026-09-17, real user report) -- the rolling window fixed the original
    bug above but introduced a new confusion: near the end of the year the
    button list mixed in several next-year months with no year shown on
    the button label at all ("ม.ค."/"ก.พ." etc. look identical whether
    they mean this year or next), so a reporter had no way to tell which
    "ม.ค." button they were actually picking. Limiting the window to the
    current year removes the ambiguity entirely, since every month shown
    can only ever mean this year. The empty-list fallback below (current
    month is December and `day` has already passed within it, so no month
    is left in the current year that can hold it) is the one case that
    still has to reach into next year -- there is genuinely no other valid
    occurrence to offer."""
    _chat_state[chat_id] = {
        "flow": "new_ticket",
        "step": "due_month",
        "category": category,
        "asset_id": asset_id or 0,
        "asset_note": asset_note,
        "priority": "high",
        "day": day,
        "message_id": message_id,
    }
    today = _thai_today()
    valid_months = []
    for month in range(today.month, 13):
        try:
            if date(today.year, month, day) >= today:
                valid_months.append(month)
        except ValueError:
            continue  # day doesn't exist in this month (e.g. 31 in April)
    if not valid_months:
        # Only reachable when today.month == 12 and `day` has already
        # passed within December -- no month is left in the current year
        # that can hold it, so fall back to the nearest next-year occurrence.
        for month in range(1, 13):
            try:
                if date(today.year + 1, month, day) >= today:
                    valid_months.append(month)
                    break
            except ValueError:
                continue
    rows = [
        [{"text": _THAI_MONTHS[m], "callback_data": f"duem:{m}"}
         for m in valid_months[i:i + 3]]
        for i in range(0, len(valid_months), 3)
    ]
    rows.append([{"text": "❌ ยกเลิก", "callback_data": "end"}])
    edit(token, chat_id, message_id,
         f"ลักษณะปัญหา: <b>{CATEGORY_LABEL[category]}</b>\n"
         f"ความจำเป็น: <b>{_prio_display(Priority.HIGH)}</b>\n\n"
         f"<b>กำหนดเสร็จ</b> — วันที่ {day} เดือนอะไร?\n"
         f"<i>วันนี้: {_buddhist_date(today.strftime('%d/%m/%Y'))}</i>",
         reply_markup={"inline_keyboard": rows})


def _ask_description(token, chat_id, message_id, category: str,
                     asset_id: int, priority: str = "normal",
                     asset_note: str | None = None,
                     due_date: str | None = None,
                     error: str | None = None,
                     new_message: bool = False):
    """Final text-input step of /new: ask user to type the problem details.
    Mandatory, no skip -- IT needs a real description to work the ticket.

    `new_message=True` sends this as a brand-new message instead of editing
    the prior button screen -- the first time this step is reached, it
    used to blend into the button screen above it and reporters weren't
    sure they were expected to type a reply. A distinct new message makes
    that obvious. Validation re-prompts (too-short description) pass
    `new_message=False` (default) to edit that same message in place,
    same convention as every other mandatory step in this flow."""
    # Build a compact summary of what was chosen so far
    summary = (f"ลักษณะปัญหา: <b>{CATEGORY_LABEL[category]}</b>\n"
               f"ความจำเป็น: <b>{_prio_display(priority)}</b>")
    if asset_note:
        summary += f"\nอุปกรณ์: <b>{_truncate(asset_note, 40)}</b>"
    if due_date:
        summary += f"\nกำหนดเสร็จ: <b>{_buddhist_date(due_date)}</b>"
    prefix = f"⚠️ {error}\n\n" if error else ""
    text = (f"{prefix}{summary}\n\n"
            f"✏️ <b>กรุณาพิมพ์รายละเอียดปัญหา</b> ที่พบมาในข้อความถัดไป "
            f"(อย่างน้อย {_MIN_DESCRIPTION_LEN} ตัวอักษร)")
    kb = {"inline_keyboard": [[{"text": "❌ ยกเลิก", "callback_data": "end"}]]}
    if new_message:
        result = send(token, chat_id, text, reply_markup=kb)
        message_id = (result.get("result") or {}).get("message_id", message_id)
    else:
        edit(token, chat_id, message_id, text, reply_markup=kb)
    _chat_state[chat_id] = {
        "flow": "new_ticket",
        "step": "description",
        "category": category,
        "asset_id": asset_id or 0,
        "priority": priority,
        "asset_note": asset_note,
        "due_date": due_date,
        "message_id": message_id,
    }


def _confirm_new_ticket(token, chat_id, message_id, category: str,
                        asset_id: int, priority: str,
                        description: str, asset_note: str | None = None,
                        due_date: str | None = None):
    """Final review step of /new -- shows everything picked so far and
    waits for an explicit ✅ ส่งใบงาน tap before _create_ticket() actually
    runs. ❌ ยกเลิก ends the conversation outright (same as every other
    "end" button) rather than looping back to re-collect answers --
    starting over means typing /new again."""
    _chat_state[chat_id] = {
        "flow": "new_ticket",
        "step": "confirm",
        "category": category,
        "asset_id": asset_id or 0,
        "priority": priority,
        "asset_note": asset_note,
        "due_date": due_date,
        "description": description,
        "message_id": message_id,
    }
    with SessionLocal() as db:
        asset = db.get(Asset, asset_id) if asset_id else None
        device_line = (_asset_label(asset) if asset
                      else (asset_note.strip() if asset_note else "ไม่ระบุ"))
    summary = (f"<b>ตรวจสอบก่อนส่งใบงาน</b>\n\n"
               f"ลักษณะปัญหา: <b>{CATEGORY_LABEL[category]}</b>\n"
               f"ความจำเป็น: <b>{_prio_display(priority)}</b>\n"
               f"อุปกรณ์: <b>{_truncate(device_line, 40)}</b>\n")
    if due_date:
        summary += f"กำหนดเสร็จ: <b>{_buddhist_date(due_date)}</b>\n"
    summary += f"รายละเอียด: {_truncate(description, 200)}"
    edit(token, chat_id, message_id, summary,
         reply_markup={"inline_keyboard": [
             [{"text": "✅ ส่งใบงาน", "callback_data": "confirm_new"}],
             [{"text": "❌ ยกเลิก", "callback_data": "end"}],
         ]})


def _create_ticket(token, chat_id, category: str, asset_id: int | None,
                   description: str | None, message_id: int | None = None,
                   priority: str = Priority.NORMAL,
                   asset_note: str | None = None,
                   due_date_str: str | None = None):
    if category not in TicketCategory.ALL:
        return
    if priority not in Priority.ALL:
        priority = Priority.NORMAL
    with SessionLocal() as db:
        emp = _employee_for_chat(db, chat_id)
        if not emp:
            return
        asset = db.get(Asset, asset_id) if asset_id else None
        cat_label = CATEGORY_LABEL[category]
        desc = (description or "").strip() or None

        # When user typed a manual device name, prepend it to description
        device_label = (asset_note or "").strip()
        if device_label and not asset:
            note_prefix = f"[อุปกรณ์: {device_label}]\n"
            desc = (note_prefix + (desc or "")).strip() or None

        title = (desc.splitlines()[0][:80] if desc
                 else f"แจ้งปัญหา {cat_label}")

        # due_date_str, when present, was already resolved to a valid,
        # non-past date (Gregorian dd/mm/yyyy) by the button-driven
        # day/month picker -- see _resolve_due_date() / the "duem:"
        # callback in handle_callback().
        due_date_obj = (datetime.strptime(due_date_str.strip(), "%d/%m/%Y").date()
                        if due_date_str else None)

        t = Ticket(
            code=gen_ticket_code(db),
            asset_id=asset.id if asset else None,
            employee_id=emp.id,
            reporter_name=emp.name,
            reporter_contact=emp.email or emp.phone,
            department=emp.department,
            branch=emp.branch,
            category=category,
            priority=priority,
            title=title,
            description=desc,
            due_date=due_date_obj,
            status=TicketStatus.STALLED,
        )
        db.add(t)
        db.flush()
        assigned_to = asn.assign_new_ticket(db, t)
        _enqueue_new_ticket_admin_pings(db, t, assigned_to)
        db.commit()
        db.refresh(t)
        msg = (f"✅ <b>ส่งใบงานเรียบร้อย</b>\n\n"
               f"📋 {t.code}\n"
               f"ลักษณะปัญหา: {cat_label}\n")
        if asset:
            msg += f"อุปกรณ์: {_asset_label(asset)}\n"
        elif device_label:
            msg += f"อุปกรณ์: {_truncate(device_label, 40)}\n"
        if due_date_obj:
            msg += f"กำหนดเสร็จ: {_buddhist_date(due_date_obj.strftime('%d/%m/%Y'))}\n"
        if desc:
            msg += f"รายละเอียด: {_truncate(desc, 80)}\n"
        if assigned_to:
            who = assigned_to.full_name or assigned_to.username
            msg += f"ผู้รับผิดชอบ: <b>{who}</b>\n"
        else:
            msg += "<i>รอแอดมินรับงาน</i>\n"
        msg += "\nจะมีแจ้งเตือนเมื่อสถานะเปลี่ยน"
    _chat_state.pop(chat_id, None)
    if message_id:
        edit(token, chat_id, message_id, msg, reply_markup=kb_continue_or_end())
    else:
        send(token, chat_id, msg, reply_markup=kb_continue_or_end())


def _enqueue_new_ticket_admin_pings(db, ticket: Ticket, assigned_to: User | None):
    """Tell IT staff about the new ticket — **mirrored web + Telegram**.

    Per user request: notifications must arrive on BOTH channels with the
    same content. Web bell badge + Telegram push fire from the same call
    so admin sees the same alert wherever they're looking.

      * round-robin → only the picked assignee gets pinged
      * self-pull / no assignee → broadcast to every eligible admin

    Round-robin already fires the web_notify inside assign_new_ticket
    (assignee path). Pool-mode admins didn't get a web notification
    before — now they do, matching what the Telegram outbox does.
    """
    payload = json.dumps({
        "code": ticket.code,
        "title": ticket.title,
        "priority": ticket.priority,
        "reporter": ticket.reporter_name,
        "department": ticket.department,
    }, ensure_ascii=False)

    # Determine targets
    if assigned_to:
        targets = [assigned_to]
        tg_kind = NotificationKind.TICKET_ASSIGNED
        web_kind = WebNotificationKind.TICKET_ASSIGNED
        # web_notify for assignee already fired in assign_new_ticket;
        # don't double-notify the web side.
        web_already_notified = True
    else:
        targets = asn.eligible_admins(db)
        tg_kind = NotificationKind.TICKET_CREATED_ADMIN
        # Reuse TICKET_ASSIGNED — same urgency tier ("งานเข้ามาที่คุณ" vs
        # "งานเข้ามาที่พูล"); title text discriminates.
        web_kind = WebNotificationKind.TICKET_ASSIGNED
        web_already_notified = False

    # Build a single human-readable text shared by both channels so the
    # admin sees the same alert content on web + Telegram.
    prio = ticket.priority or Priority.NORMAL
    prio_label = "🔴 ด่วน" if prio == Priority.HIGH else (
        "🟡 ต่ำ" if prio == Priority.LOW else "")
    title_text = (f"งานใหม่ {ticket.code}" + (f" · {prio_label}" if prio_label else ""))
    body_text = f"{ticket.title} (ผู้แจ้ง: {ticket.reporter_name or '—'})"
    link = f"/tickets/{ticket.id}"

    for u in targets:
        # --- Telegram push (only if user connected the bot) ---
        if u.telegram_chat_id:
            db.add(NotificationOutbox(
                kind=tg_kind, chat_id=u.telegram_chat_id,
                ticket_id=ticket.id, payload=payload,
            ))
        # --- Web bell notification (only when not already done by
        # assign_new_ticket) ---
        if not web_already_notified:
            web_notify(db, u.id, web_kind,
                       title=title_text, body=body_text, link=link,
                       # The NotificationOutbox row above already pushes this
                       # exact event to Telegram for every target -- don't
                       # also fire the generic bell mirror on top of it.
                       mirror_telegram=False)


# === Callback dispatcher ====================================================
def handle_callback(token, chat_id, message_id, data, cb_id):
    ack(token, cb_id)

    # ── 5-minute button expiry ───────────────────────────────────────────────
    # "end" is always allowed so the user can dismiss expired messages cleanly.
    if data != "end":
        key = _kb_key(chat_id, message_id)
        if key in _kb_expires and time.time() > _kb_expires[key]:
            _clear_kb_expiry(chat_id, message_id)
            _chat_state.pop(chat_id, None)
            edit(token, chat_id, message_id,
                 "⏱ หมดเวลา — ปุ่มนี้ใช้ไม่ได้แล้ว\n\n"
                 "พิมพ์ /new เพื่อแจ้งซ่อมใหม่ หรือ /help เพื่อดูคำสั่ง",
                 reply_markup={"inline_keyboard": []})
            return

    if data == "end":
        # Also clears any half-finished /new state -- without this, ending
        # mid-flow (e.g. from the due_date/description/confirm steps) left
        # stale state behind, so the next plain-text message the user sent
        # (unrelated to /new) would get misread as a reply to the abandoned
        # flow's last question.
        _chat_state.pop(chat_id, None)
        edit(token, chat_id, message_id,
             "ปิดการสนทนาเรียบร้อย 👋\nพิมพ์ /help เมื่อต้องการใช้งานอีกครั้ง")
        return
    if data == "list":
        handle_status(token, chat_id, message_id=message_id)
        return
    if data == "new":
        _start_new_ticket(token, chat_id, message_id)
        return
    if data.startswith("view:"):
        tid = int(data.split(":", 1)[1])
        with SessionLocal() as db:
            t = db.get(Ticket, tid)
            if (not t or not t.employee
                    or t.employee.telegram_chat_id != chat_id):
                edit(token, chat_id, message_id, "ไม่พบใบงาน")
                return
            edit(token, chat_id, message_id, _format_ticket(t),
                 reply_markup=kb_ticket_actions(t.id))
        return
    if data.startswith("history:"):
        tid = int(data.split(":", 1)[1])
        with SessionLocal() as db:
            t = db.get(Ticket, tid)
            if (not t or not t.employee
                    or t.employee.telegram_chat_id != chat_id):
                return
            lines = [f"📜 <b>ประวัติ {t.code}</b>", ""]
            # Internal staffing housekeeping (auto-assign/claim/reassign) is
            # never shown to the reporter -- raw actor/type/round-robin
            # wording is internal terminology, not something a reporter
            # needs or should see. Only the ticket's own lifecycle
            # (created, status change, staff comment) is reporter-facing.
            visible = [e for e in t.events
                       if e.type in (EventType.CREATED,
                                     EventType.STATUS_CHANGED,
                                     EventType.COMMENT)]
            if not visible:
                lines.append("<i>ยังไม่มีประวัติ</i>")
            supervisor_usernames = {
                u.username for u in db.query(User.username)
                .filter(User.role == UserRole.SUPERVISOR)
            }
            for e in visible:
                ts = (e.created_at.strftime("%d/%m/%Y %H:%M")
                      if e.created_at else "")
                if e.type == EventType.CREATED:
                    lines.append(f"<b>{ts}</b> · 🆕 แจ้งปัญหาเข้าระบบ")
                elif e.type == EventType.STATUS_CHANGED:
                    frm = STATUS_LABEL.get(e.from_status, e.from_status or "-")
                    to = STATUS_LABEL.get(e.to_status, e.to_status or "-")
                    lines.append(f"<b>{ts}</b> · 🔄 เปลี่ยนสถานะ: {frm} → {to}")
                    if e.note:
                        lines.append(f"   └ {e.note}")
                elif e.type == EventType.COMMENT:
                    who = " (หัวหน้า)" if e.actor in supervisor_usernames else ""
                    lines.append(f"<b>{ts}</b> · 💬 ความคิดเห็นจากทีมไอที{who}")
                    if e.note:
                        lines.append(f"   └ {e.note}")
            edit(token, chat_id, message_id, "\n".join(lines),
                 reply_markup=kb_continue_or_end())
        return
    # /new flow callbacks:
    #   cat:<key> → asset:<key>:<id|manual> → prio:<key>:<id>:<priority> →
    #   [due_date day/month picker if priority==high: duer:<range> →
    #   dued:<day> → duem:<month>] → description text (both mandatory) →
    #   confirm_new (review screen, ✅ ส่งใบงาน actually creates it)
    if data == "confirm_new":
        state = _chat_state.get(chat_id)
        if not state or state.get("step") != "confirm":
            return
        _create_ticket(
            token, chat_id,
            category=state.get("category"),
            asset_id=state.get("asset_id") or None,
            description=state.get("description"),
            message_id=message_id,
            priority=state.get("priority", "normal"),
            asset_note=state.get("asset_note"),
            due_date_str=state.get("due_date"),
        )
        return
    if data.startswith("cat:"):
        _pick_asset(token, chat_id, message_id, data.split(":", 1)[1])
        return
    if data.startswith("asset:"):
        _, category, asset_id_s = data.split(":", 2)
        if asset_id_s == "manual":
            _ask_device_name(token, chat_id, message_id, category)
        else:
            asset_id = int(asset_id_s) if asset_id_s != "0" else None
            _pick_priority(token, chat_id, message_id, category, asset_id or 0)
        return
    if data.startswith("prio:"):
        _, category, asset_id_s, priority = data.split(":", 3)
        asset_id = int(asset_id_s) if asset_id_s != "0" else None
        state = _chat_state.get(chat_id, {})
        asset_note = state.get("asset_note")
        if priority == "high":
            _ask_due_date_range(token, chat_id, message_id, category,
                                asset_id or 0, asset_note=asset_note)
        else:
            edit(token, chat_id, message_id,
                 f"ลักษณะปัญหา: <b>{CATEGORY_LABEL[category]}</b>\n"
                 f"ความจำเป็น: <b>{_prio_display(priority)}</b>",
                 reply_markup={"inline_keyboard": []})
            _ask_description(token, chat_id, message_id,
                             category, asset_id or 0, priority=priority,
                             asset_note=asset_note, new_message=True)
        return
    if data.startswith("duer:"):
        state = _chat_state.get(chat_id, {})
        if state.get("step") != "due_range":
            return
        idx = int(data.split(":", 1)[1])
        if idx < 0 or idx >= len(_DAY_RANGES):
            return
        _ask_due_date_day(token, chat_id, message_id, state["category"],
                          state.get("asset_id") or 0, idx,
                          asset_note=state.get("asset_note"))
        return
    if data.startswith("dued:"):
        state = _chat_state.get(chat_id, {})
        if state.get("step") != "due_day":
            return
        day = int(data.split(":", 1)[1])
        _ask_due_date_month(token, chat_id, message_id, state["category"],
                            state.get("asset_id") or 0, day,
                            asset_note=state.get("asset_note"))
        return
    if data.startswith("duem:"):
        state = _chat_state.get(chat_id, {})
        if state.get("step") != "due_month":
            return
        month = int(data.split(":", 1)[1])
        category = state["category"]
        asset_id = state.get("asset_id") or 0
        asset_note = state.get("asset_note")
        d = _resolve_due_date(state.get("day"), month)
        if d is None:
            _ask_due_date_range(
                token, chat_id, message_id, category, asset_id,
                asset_note=asset_note,
                error="วันที่นี้ไม่มีในเดือนที่เลือก กรุณาเลือกวันที่ใหม่")
            return
        due_date_str = d.strftime("%d/%m/%Y")
        edit(token, chat_id, message_id,
             f"ลักษณะปัญหา: <b>{CATEGORY_LABEL[category]}</b>\n"
             f"ความจำเป็น: <b>{_prio_display(Priority.HIGH)}</b>\n"
             f"กำหนดเสร็จ: <b>{_buddhist_date(due_date_str)}</b>",
             reply_markup={"inline_keyboard": []})
        _ask_description(token, chat_id, message_id, category, asset_id,
                         priority="high", asset_note=asset_note,
                         due_date=due_date_str, new_message=True)
        return
    # Unknown
    edit(token, chat_id, message_id, "คำสั่งนี้ใช้ไม่ได้แล้ว — พิมพ์ /help เพื่อดูคำสั่งใหม่")


# === Outbox dispatcher ======================================================
def _render_outbox(n: NotificationOutbox) -> tuple[str, dict | None]:
    try:
        p = json.loads(n.payload or "{}")
    except json.JSONDecodeError:
        p = {}
    prio = Priority.LABELS.get(p.get("priority", ""), p.get("priority", "-"))
    if n.kind == NotificationKind.TICKET_STATUS:
        new = p.get("to_status", "")
        text = (
            f"{STATUS_EMOJI.get(new, '•')} <b>{p.get('code','')}</b> "
            f"อัปเดต\nสถานะ: <b>{STATUS_LABEL.get(new, new)}</b>"
        )
        if p.get("note"):
            text += f"\nหมายเหตุ: {p['note']}"
        return text, kb_ticket_actions(n.ticket_id) if n.ticket_id else None
    if n.kind == NotificationKind.TICKET_ASSIGNED:
        text = (
            f"🔔 <b>งานใหม่</b>\n"
            f"📋 {p.get('code','')} — {p.get('title','')}\n"
            f"ผู้แจ้ง: {p.get('reporter','-')} "
            f"({p.get('department','-')})\n"
            f"ความสำคัญ: {prio}"
        )
        return text, kb_ticket_actions(n.ticket_id) if n.ticket_id else None
    if n.kind == NotificationKind.TICKET_CREATED_ADMIN:
        text = (
            f"📥 <b>ใบงานใหม่รอผู้รับผิดชอบ</b>\n"
            f"📋 {p.get('code','')} — {p.get('title','')}\n"
            f"ผู้แจ้ง: {p.get('reporter','-')} "
            f"({p.get('department','-')})\n"
            f"ความสำคัญ: {prio}"
        )
        return text, kb_ticket_actions(n.ticket_id) if n.ticket_id else None
    if n.kind == NotificationKind.BELL_MIRROR:
        text = f"🔔 <b>{p.get('title', '')}</b>"
        if p.get("body"):
            text += f"\n{p['body']}"
        return text, None
    return f"แจ้งเตือน: {n.kind}", None


def _drain_outbox(token):
    with SessionLocal() as db:
        rows = (db.query(NotificationOutbox)
                .filter(NotificationOutbox.sent_at.is_(None),
                        NotificationOutbox.attempts < 5)
                .order_by(NotificationOutbox.id).limit(20).all())
        if not rows:
            return
        for n in rows:
            text, kb = _render_outbox(n)
            res = send(token, n.chat_id, text, reply_markup=kb)
            if res.get("ok"):
                n.sent_at = datetime.utcnow()
            else:
                n.attempts += 1
                n.last_error = (res.get("description") or "")[:500]
        db.commit()


# === Main loop ==============================================================
def _dispatch(token, update):
    if "message" in update:
        msg = update["message"]
        chat_id = str(msg["chat"]["id"])
        text = msg.get("text", "")
        if not text:
            return
        parts = text.split()
        cmd = parts[0].lower()
        if cmd.startswith("/start"):
            # A deep-link payload (t.me/<bot>?start=<token>) arrives as a
            # second space-separated argument on the same /start message --
            # that's the "Smart Login" QR flow, not the normal first-contact
            # greeting.
            if len(parts) > 1:
                handle_start_with_token(token, chat_id, parts[1])
            else:
                handle_start(token, chat_id)
        elif cmd.startswith("/help"):
            handle_help(token, chat_id)
        elif cmd.startswith("/status"):
            handle_status(token, chat_id)
        elif cmd.startswith("/new"):
            _start_new_ticket(token, chat_id)
        elif cmd.startswith("/myid"):
            # Must come before /me — startswith("/me") would catch /myid too
            handle_myid(token, chat_id)
        elif cmd.startswith("/me"):
            handle_me(token, chat_id)
        elif cmd.startswith("/"):
            send(token, chat_id, "ไม่รู้จักคำสั่งนี้ — พิมพ์ /help")
        else:
            state = _chat_state.get(chat_id, {})
            if state.get("awaiting") == "email":
                handle_register_email(token, chat_id, text)
            elif (state.get("flow") == "new_ticket"
                  and state.get("step") == "device_name"):
                # User typed a manual device name — stash it and show priority picker.
                # State is kept (no step key) so the prio callback can read asset_note.
                category = state.get("category")
                mid = state.get("message_id")
                _chat_state[chat_id] = {
                    "flow": "new_ticket",
                    "category": category,
                    "asset_note": text.strip(),
                }
                _pick_priority(token, chat_id, mid, category, 0)
            elif (state.get("flow") == "new_ticket"
                  and state.get("step") == "description"):
                # Mandatory now -- re-prompt in place if too short instead of
                # creating a ticket IT can't act on (mirrors the same
                # >= 10 char check ticket_new_submit() does on the web form).
                if len(text.strip()) < _MIN_DESCRIPTION_LEN:
                    _ask_description(
                        token, chat_id, state.get("message_id"),
                        state.get("category"), state.get("asset_id") or 0,
                        priority=state.get("priority", "normal"),
                        asset_note=state.get("asset_note"),
                        due_date=state.get("due_date"),
                        error=f"กรุณาอธิบายปัญหาอย่างน้อย {_MIN_DESCRIPTION_LEN} ตัวอักษร",
                    )
                else:
                    _confirm_new_ticket(
                        token, chat_id, state.get("message_id"),
                        category=state.get("category"),
                        asset_id=state.get("asset_id") or 0,
                        priority=state.get("priority", "normal"),
                        description=text,
                        asset_note=state.get("asset_note"),
                        due_date=state.get("due_date"),
                    )
            else:
                send(token, chat_id, "พิมพ์ /help เพื่อดูคำสั่ง")
    elif "callback_query" in update:
        cb = update["callback_query"]
        handle_callback(
            token,
            str(cb["message"]["chat"]["id"]),
            cb["message"]["message_id"],
            cb.get("data", ""),
            cb["id"],
        )


def run(token: str, stop_event: threading.Event):
    log.info("Telegram bot worker started.")
    offset = None
    while not stop_event.is_set():
        try:
            # Long-poll, but cap at 25s so we wake up and drain the outbox
            # at least every half-minute even if nobody's chatting.
            params = {"timeout": 25, "limit": 50}
            if offset is not None:
                params["offset"] = offset
            res = _call(token, "getUpdates", http_timeout=35.0, **params)
            if res.get("ok"):
                for update in res.get("result", []):
                    offset = update["update_id"] + 1
                    try:
                        _dispatch(token, update)
                    except Exception:
                        log.exception("update dispatch failed")
            _drain_outbox(token)
        except Exception:
            log.exception("bot loop error")
            time.sleep(2)
    log.info("Telegram bot worker stopped.")


# Module-level singleton so the worker can be hot-stopped/started from
# the Settings → ระบบ tab without restarting the FastAPI process. Only one
# worker may be running at a time (the polling offset would otherwise drift).
_bot_state: dict = {"stopper": None, "thread": None}


def is_running() -> bool:
    t = _bot_state.get("thread")
    return bool(t and t.is_alive())


def stop() -> None:
    """Signal the running worker to exit. Idempotent."""
    stopper = _bot_state.get("stopper")
    if stopper:
        stopper()
    _bot_state["stopper"] = None
    _bot_state["thread"] = None


def start_in_background(token: str):
    """Spawn the worker as a daemon thread. If one is already running, stops
    it first so the new token takes effect. Returns the stop() callable
    (also reachable via the module-level `stop()`)."""
    if is_running():
        stop()
    if not token:
        return None
    stop_event = threading.Event()
    t = threading.Thread(
        target=run, args=(token, stop_event),
        daemon=True, name="telegram-bot",
    )
    t.start()
    _bot_state["stopper"] = stop_event.set
    _bot_state["thread"] = t
    return stop_event.set
