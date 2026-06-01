"""SMTP email sender — used only for the password-reset link today.

When `settings.smtp_host` is empty, `send_password_reset_email` returns
False and the caller surfaces "ระบบส่งอีเมลยังไม่ได้ตั้งค่า — ติดต่อแอดมิน"
to the user. This keeps the rest of the app working even without an SMTP
provider configured (TrueNAS default).

Uses stdlib smtplib + email — no external deps.
"""
from __future__ import annotations

import logging
import smtplib
import ssl
from email.message import EmailMessage

from .config import get_settings

log = logging.getLogger("email_sender")
settings = get_settings()


def smtp_configured() -> bool:
    return bool(settings.smtp_host)


def _send(to_addr: str, subject: str, body_plain: str, body_html: str) -> bool:
    if not settings.smtp_host:
        log.info("smtp_host empty, skipping email to %s", to_addr)
        return False
    msg = EmailMessage()
    msg["From"] = settings.smtp_from
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg.set_content(body_plain)
    msg.add_alternative(body_html, subtype="html")
    try:
        if settings.smtp_use_ssl:
            ctx = ssl.create_default_context()
            with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port,
                                  context=ctx, timeout=15) as s:
                if settings.smtp_user:
                    s.login(settings.smtp_user, settings.smtp_password)
                s.send_message(msg)
        else:
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as s:
                if settings.smtp_use_tls:
                    s.starttls(context=ssl.create_default_context())
                if settings.smtp_user:
                    s.login(settings.smtp_user, settings.smtp_password)
                s.send_message(msg)
        return True
    except Exception:
        log.exception("SMTP send failed (host=%s to=%s)",
                      settings.smtp_host, to_addr)
        return False


def send_password_reset_email(
    to_addr: str, username: str, reset_url: str,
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
    return _send(to_addr, subject, plain, html)
