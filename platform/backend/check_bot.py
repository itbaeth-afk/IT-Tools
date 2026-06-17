"""Diagnostic — prints the Telegram bot token currently in DB and verifies it
against the Telegram Bot API. Run from platform/backend with:

    .venv\\Scripts\\python.exe check_bot.py
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

from app.database import SessionLocal
from app import runtime_config


def main() -> int:
    with SessionLocal() as db:
        token = runtime_config.telegram_token(db)

    if not token:
        print("X ไม่มี token ใน DB และ .env (TELEGRAM_BOT_TOKEN) ก็ว่าง")
        print("  -> ไป /settings?tab=system -> Telegram bot -> แก้ไข -> paste token")
        return 1

    print(f"พบ token ใน DB / env (len={len(token)}, prefix={token[:6]}...)")
    if ":" not in token:
        print("X token format ผิด -- ต้องเป็น <bot_id>:<hash>")
        return 1

    print("\nกำลังทดสอบกับ Telegram API (getMe)...")
    try:
        url = f"https://api.telegram.org/bot{token}/getMe"
        with urllib.request.urlopen(url, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if data.get("ok"):
            r = data["result"]
            print(f"OK ใช้งานได้")
            print(f"  Bot name      : {r.get('first_name')}")
            print(f"  Bot username  : @{r.get('username')}")
            print(f"  Bot ID        : {r.get('id')}")
            print()
            print(f"   -> ใน Telegram ของคุณ ต้องคุยกับ @{r.get('username')}")
            print(f"   -> ถ้าคุยกับบอทอื่น มันจะไม่ตอบ!")

            # ---- check webhook (would block long-polling) ----
            print()
            print("กำลังเช็ค webhook (ถ้าตั้งไว้จะบล็อก long-polling)...")
            wh_url = f"https://api.telegram.org/bot{token}/getWebhookInfo"
            with urllib.request.urlopen(wh_url, timeout=10) as resp:
                wh = json.loads(resp.read().decode("utf-8"))
            wh_set = wh.get("result", {}).get("url", "")
            if wh_set:
                print(f"!! เจอ webhook: {wh_set}")
                print("   -> getUpdates จะถูกบล็อก 409 ตลอด")
                print("   -> กำลังลบ webhook ให้อัตโนมัติ...")
                del_url = f"https://api.telegram.org/bot{token}/deleteWebhook?drop_pending_updates=true"
                with urllib.request.urlopen(del_url, timeout=10) as resp:
                    rr = json.loads(resp.read().decode("utf-8"))
                if rr.get("ok"):
                    print("   OK ลบ webhook แล้ว -> กลับไปกด 'หยุดบอท' แล้วกด 'เริ่มบอท' ที่หน้าเว็บ")
                else:
                    print(f"   X ลบไม่สำเร็จ: {rr}")
            else:
                print("OK ไม่มี webhook (ใช้ long-polling ได้)")

            # ---- check pending updates queue ----
            print()
            print("กำลังเช็ค pending updates...")
            up_url = f"https://api.telegram.org/bot{token}/getUpdates?limit=5&timeout=0"
            with urllib.request.urlopen(up_url, timeout=15) as resp:
                up = json.loads(resp.read().decode("utf-8"))
            if up.get("ok"):
                results = up.get("result", [])
                print(f"   มี {len(results)} updates รอใน Telegram queue")
                last_chat_id = None
                for u in results[-3:]:
                    msg = u.get("message", {})
                    txt = msg.get("text", "")[:60]
                    frm = msg.get("from", {}).get("first_name", "?")
                    cid = msg.get("chat", {}).get("id")
                    if cid:
                        last_chat_id = cid
                    print(f"     - update {u.get('update_id')}: \"{txt}\" from {frm} (chat_id={cid})")

                # ---- direct sendMessage test ----
                if last_chat_id:
                    print()
                    print(f"กำลังลองส่ง test message ตรงไปยัง chat_id={last_chat_id}...")
                    send_url = f"https://api.telegram.org/bot{token}/sendMessage"
                    payload = json.dumps({
                        "chat_id": last_chat_id,
                        "text": "TEST จาก check_bot.py — ถ้าเห็นข้อความนี้ = bot ส่งข้อความได้ปกติ, ปัญหาอยู่ที่ backend worker",
                    }).encode("utf-8")
                    req = urllib.request.Request(
                        send_url, data=payload,
                        headers={"Content-Type": "application/json"},
                    )
                    try:
                        with urllib.request.urlopen(req, timeout=10) as resp:
                            sr = json.loads(resp.read().decode("utf-8"))
                        if sr.get("ok"):
                            print("OK ส่งสำเร็จ -> เช็ค Telegram ของคุณ")
                            print("   ถ้าเห็นข้อความ TEST -> reply mechanism ปกติ; backend worker มีปัญหา")
                            print("   ถ้าไม่เห็น -> bot ถูก block หรือ privacy mode ผิด")
                        else:
                            print(f"X ส่งไม่สำเร็จ: {sr}")
                    except urllib.error.HTTPError as ee:
                        eb = ""
                        try:
                            eb = ee.read().decode("utf-8", errors="replace")
                        except Exception:
                            pass
                        print(f"X HTTP {ee.code}: {eb[:300]}")
                        if ee.code == 403:
                            print("   -> user block บอทไว้ -> เปิด Telegram ของ user ปลด block")
                else:
                    print("   -> ลองพิมพ์ /start ในบอทแล้วรัน script นี้อีกที — ควรเห็น 1 update")
            return 0
        else:
            print(f"X Telegram ตอบ: {data}")
            return 1
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        print(f"X HTTP {e.code}: {body[:300]}")
        if e.code == 401:
            print("\n   -> token ผิด/ถูกเพิกถอน")
            print("   -> ไป @BotFather -> /mybots -> เลือกบอท -> API Token -> copy")
            print("   -> paste ใหม่ใน /settings?tab=system")
        return 1
    except Exception as e:
        print(f"X เชื่อมต่อไม่ได้: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
