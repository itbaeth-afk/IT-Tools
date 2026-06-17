"""ดึง update ที่ค้าง queue แล้วเรียก _dispatch จำลอง worker จริง --
ถ้ามี exception จะแสดง stack trace เต็ม (ต่างจาก worker ที่กลืน log อย่างเดียว)
"""
from __future__ import annotations

import json
import sys
import traceback
import urllib.request

from app.database import SessionLocal
from app import runtime_config, telegram_bot


def main() -> int:
    with SessionLocal() as db:
        token = runtime_config.telegram_token(db)
    if not token:
        print("X ไม่มี token")
        return 1

    print("กำลังดึง pending update...")
    url = f"https://api.telegram.org/bot{token}/getUpdates?limit=5&timeout=0"
    with urllib.request.urlopen(url, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    updates = data.get("result", [])
    if not updates:
        print("X ไม่มี update รอใน queue -- ส่ง /start ในบอทก่อนแล้วรันใหม่")
        print("   (อย่าให้ backend worker รันอยู่ ไม่งั้นมันจะกินไปก่อน)")
        return 1

    u = updates[-1]
    print(f"จะลอง dispatch update: {json.dumps(u, ensure_ascii=False)[:200]}")
    print()
    print("=" * 60)

    try:
        telegram_bot._dispatch(token, u)
        print("=" * 60)
        print("OK _dispatch รันเสร็จไม่มี exception")
        print("   -> เช็ค Telegram ว่ามีข้อความตอบกลับหรือไม่")
    except Exception:
        print("=" * 60)
        print("X _dispatch ระเบิด:")
        traceback.print_exc()
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
