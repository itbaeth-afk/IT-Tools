"""SMTP email sender — used only for the password-reset link today.

Reads SMTP config from `runtime_config.smtp_config()` so admins can edit
host/port/user/password from Settings → ระบบ without restarting the
server. When `host` is empty, the caller should treat email as disabled
and surface "ระบบส่งอีเมลยังไม่ได้ตั้งค่า — ติดต่อแอดมิน".

Uses stdlib smtplib + email — no external deps.
"""
from __future__ import annotations

import logging
import smtplib
import ssl
import threading
from email.message import EmailMessage
from html import escape as _esc
from typing import Any

from sqlalchemy.orm import Session

from . import runtime_config

log = logging.getLogger("email_sender")


def smtp_configured(db: Session) -> bool:
    return bool(runtime_config.smtp_config(db).get("host"))


def _send_with_cfg(cfg: dict[str, Any], to_addr: str, subject: str,
                   body_plain: str, body_html: str) -> None:
    """Deliver one message. Raises on any SMTP failure -- callers decide
    whether to swallow it. Takes a resolved config dict (not a Session) so
    it can run on a background thread with no DB access of its own."""
    msg = EmailMessage()
    msg["From"] = cfg["from"]
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg.set_content(body_plain)
    msg.add_alternative(body_html, subtype="html")
    if cfg["use_ssl"]:
        ctx = ssl.create_default_context()
        with smtplib.SMTP_SSL(cfg["host"], cfg["port"],
                              context=ctx, timeout=15) as s:
            if cfg["user"]:
                s.login(cfg["user"], cfg["password"])
            s.send_message(msg)
    else:
        with smtplib.SMTP(cfg["host"], cfg["port"], timeout=15) as s:
            if cfg["use_tls"]:
                s.starttls(context=ssl.create_default_context())
            if cfg["user"]:
                s.login(cfg["user"], cfg["password"])
            s.send_message(msg)


def _send(db: Session, to_addr: str, subject: str,
          body_plain: str, body_html: str) -> tuple[bool, str]:
    """Returns (success, error_message). error_message is "" on success
    or when host isn't configured (silent skip)."""
    cfg = runtime_config.smtp_config(db)
    if not cfg["host"]:
        log.info("smtp_host empty, skipping email to %s", to_addr)
        return False, ""
    try:
        _send_with_cfg(cfg, to_addr, subject, body_plain, body_html)
        return True, ""
    except Exception as e:
        log.exception("SMTP send failed (host=%s to=%s)", cfg["host"], to_addr)
        return False, f"{type(e).__name__}: {e}"


def notify_email_async(db: Session, to_addr: str, title: str,
                       body: str | None) -> None:
    """Fire-and-forget email mirror of a web bell notification. Reads the
    SMTP config now (a cheap DB read on the request's session) and sends on
    a daemon thread, so a slow or failing SMTP server never blocks or breaks
    the request that triggered the notification (ticket create/assign, etc.).
    No-op when SMTP isn't configured or there's no recipient address."""
    cfg = runtime_config.smtp_config(db)
    if not cfg["host"] or not to_addr:
        return
    subject = f"[IT-Tools] {title}"
    plain = f"{title}\n\n{body or ''}\n\n-- IT-Tools"
    html = f"<p><strong>{_esc(title)}</strong></p>"
    if body:
        html += f"<p>{_esc(body).replace(chr(10), '<br>')}</p>"
    html += "<p style='color:#94a3b8;font-size:.8rem'>-- IT-Tools</p>"

    def _run() -> None:
        try:
            _send_with_cfg(cfg, to_addr, subject, plain, html)
        except Exception:
            log.exception("async notify email failed (to=%s)", to_addr)

    threading.Thread(target=_run, daemon=True).start()


def send_password_reset_email(
    db: Session, to_addr: str, username: str, reset_url: str,
    expires_minutes: int,
) -> bool:
    """Returns True if the message was handed to the SMTP server.
    Failures are logged; the caller may still pretend success to the
    user to avoid leaking whether an email is registered.
    """
    subject = "[IT-Tools] รีเซ็ตรหัสผ่าน"
    plain = (
        f"สวัสดีคุณ {username},\n\n"
        f"คุณ (หรือคนอื่น) ได้ร้องขอรีเซ็ตรหัสผ่านสำหรับบัญชี IT-Tools\n"
        f"คลิกลิงก์ด้านล่างเพื่อตั้งรหัสใหม่ ลิงก์มีอายุ {expires_minutes} นาที:\n\n"
        f"{reset_url}\n\n"
        f"ถ้าไม่ได้ร้องขอ ไม่ต้องทำอะไร — ลิงก์จะหมดอายุไปเอง\n"
        f"-- IT-Tools"
    )
    html = (
        f"<p>สวัสดีคุณ <strong>{username}</strong>,</p>"
        f"<p>คุณ (หรือคนอื่น) ได้ร้องขอรีเซ็ตรหัสผ่านสำหรับบัญชี IT-Tools</p>"
        f"<p>คลิกลิงก์ด้านล่างเพื่อตั้งรหัสใหม่ "
        f"<em>ลิงก์มีอายุ {expires_minutes} นาที</em>:</p>"
        f'<p><a href="{reset_url}">{reset_url}</a></p>'
        f"<p style='color:#64748b;font-size:.85rem'>ถ้าไม่ได้ร้องขอ "
        f"ไม่ต้องทำอะไร — ลิงก์จะหมดอายุไปเอง</p>"
        f"<p style='color:#94a3b8;font-size:.8rem'>-- IT-Tools</p>"
    )
    ok, _err = _send(db, to_addr, subject, plain, html)
    return ok


def send_test_email(db: Session, to_addr: str) -> tuple[bool, str]:
    """Used by the "ทดสอบส่ง email" button in Settings → ระบบ. Returns
    (success, error_message) so the UI can show the exact SMTP error
    on failure (timeout, auth fail, etc.)."""
    subject = "[IT-Tools] ทดสอบการส่งอีเมล"
    plain = (
        "นี่คือข้อความทดสอบจาก IT-Tools\n"
        "ถ้าท่านได้รับข้อความนี้ ระบบส่งอีเมลทำงานปกติ\n"
        "-- IT-Tools"
    )
    html = (
        "<p>นี่คือ<strong>ข้อความทดสอบ</strong>จาก IT-Tools</p>"
        "<p>ถ้าท่านได้รับข้อความนี้ ระบบส่งอีเมลทำงานปกติ ✅</p>"
        "<p style='color:#94a3b8;font-size:.8rem'>-- IT-Tools</p>"
    )
    return _send(db, to_addr, subject, plain, html)
