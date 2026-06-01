# Product

## Register

product

## Users

IT admin และ supervisor ของหน่วยงาน IT ภายในองค์กรขนาด ~300 พนักงาน — ใช้เว็บแดชบอร์ดเป็นหน้าหลักในการทำงาน นั่งหน้าคอมในออฟฟิศ ใช้คู่ขนานกับ:

- **PowerShell `.exe` collector** บน USB stick — พกไปเสียบเครื่องผู้ใช้เพื่อ inventory PC
- **Telegram bot** — ช่องทางที่พนักงานทั่วไปแจ้งซ่อม (พนักงานไม่ได้ใช้เว็บโดยตรง)

งานที่ทำแต่ละวัน:
1. รับ ticket ใหม่ที่บอท/พนักงานส่งเข้ามา จ่ายงาน หรือคลาคิดเองตามโหมด
2. ปิด ticket ที่เสร็จ บันทึกการแก้ไข พิมพ์ใบ F-IT-01 เก็บใส่แฟ้ม
3. ดูภาพรวม asset — เครื่องไหน Antivirus / ประกันใกล้หมด ต้องไปต่อ
4. อัปเดต Employee/Asset/Consumable หลังบ้าน (โอนเครื่อง, เบิกเมาส์-คีย์, ฯลฯ)

## Product Purpose

แทนที่ workflow เดิม **Google Sheets + AppSheet** ด้วยระบบ self-hosted บน TrueNAS SCALE — เพื่อ:

1. **ลดเวลาแต่ละ ticket** จาก "เปิด Sheet → หา row → พิมพ์ → ปริ๊น" เป็น "ดู dashboard → ปิด → พิมพ์ใบ F-IT-01"
2. **ไม่ให้ asset health เซอร์ไพรส์** — แอดมินต้องเห็น "Antivirus หมดอายุใน 30 วัน" / "ประกันหมดแล้ว 5 เครื่อง" ก่อนที่ผู้ใช้จะมาแจ้ง
3. **คง paper trail** — ใบ F-IT-01 ฉบับพิมพ์ต้องอ่านได้เหมือนเดิมเป๊ะ (ฝ่าย audit / QMS ขอกระดาษ)
4. **One source of truth** — Employee/Asset/Ticket อยู่ในระบบเดียว, .exe collector + Telegram bot + เว็บเขียนลง DB เดียวกัน

ระบบสำเร็จเมื่อ admin ปิด ticket ได้ภายใต้ 2 นาที, เห็น expiring assets ก่อนหมดอายุ 30 วัน, ไม่ต้องกลับไปเปิด Excel อีก

## Brand Personality

**สะอาด · ใช้งานง่าย · เป็นระเบียบ** — Notion/Google Workspace ไม่ใช่ Linear/Stripe (เครื่องมือทำงาน ไม่ใช่ทูลให้คนเก่ง-flex)

Voice: ตรง ไม่อ้อม ภาษาไทยล้วน (Sarabun font, font-family thai-friendly) — ไม่ใช้ buzzword, ไม่ใช้คำใหญ่ ๆ "powerful platform" "next-gen". ปุ่ม = กริยา + กรรม ("บันทึกแล้วปิดงาน" ไม่ใช่ "OK").

Tone: เหมือนเพื่อนร่วมงานที่จัดของเก่ง — ไม่ขัดจังหวะ ไม่ขอความเห็น ไม่ตื่นเต้นกับสิ่งที่ทำเป็นกิจวัตร แค่ทำให้เห็นง่าย กดง่าย พิมพ์ส่งง่าย

## Anti-references

- **Google Sheets / AppSheet (ของเดิม)** — รูปแบบที่กำลังจะทิ้ง ห้าม fallback กลับไป: cell-grid spreadsheet feel, dropdown ซ้อน dropdown, layout แบบ "เพิ่ม column ได้เรื่อย ๆ"
- **Dark mode "cool tools look cool dark"** — IT-Tools ใช้กลางวันที่ออฟฟิศ light-source ฟลูออเรสเซนต์ — light theme เท่านั้น dark mode ไม่อยู่ใน scope
- **SaaS landing page tropes** — gradient hero, big numbers, "01/02/03" eyebrows, cards everywhere — internal tool ไม่ใช่ marketing site
- **Enterprise dense forms (SAP/Oracle)** — dropdown 30 ตัวเลือก, label ภาษาอังกฤษย่อ ๆ ที่ไม่รู้เรื่อง — admin ทำงานทุกวัน เห็นแล้วต้องสบายตา ไม่ใช่ทรมาน

## Design Principles

1. **Operator throughput before polish.** ทุก click ต้องช่วยลดเวลาทำงาน 30 วินาที — ไม่ใส่ animation/decorative UX ที่หน่วงการทำงานจริง. ปุ่มอยู่ที่ไหนวันนี้ พรุ่งนี้ต้องอยู่ที่เดิม

2. **Anticipate, don't react.** Dashboard มีหน้าที่ทำให้งานเร่งด่วนกลายเป็นงานปกติ — แสดง Antivirus ใกล้หมดอายุ / ประกันใกล้หมด / ticket ค้าง _ก่อน_ ที่ผู้ใช้จะมาแจ้ง

3. **Single source of truth, locked at the source.** Employee = ฐานข้อมูลคน, Asset.hardware = ฐานข้อมูลเครื่อง (collector เขียน เว็บอ่าน read-only), Telegram chat_id = ผูกกับ Employee. ห้ามแอดมินแก้สิ่งที่ collector รู้ดีกว่า

4. **Paper trail parity.** ใบงานที่พิมพ์จากเว็บต้องอ่านได้เหมือนใบ F-IT-01 กระดาษเดิม — เพราะระบบ audit/QMS ขอเอกสารตามฟอร์มนี้ตลอด

5. **Quiet by default.** Clean over clever. ถ้า admin รู้สึกว่าเว็บ "เยอะ" / "ตื่นตัวเกินไป" เขาจะหยุดเชื่อข้อมูล — alert/badge ต้องสงวนไว้สำหรับสถานการณ์ที่ต้องการ action จริง

## Accessibility & Inclusion

- **WCAG AA** — body text contrast ≥ 4.5:1, large text ≥ 3:1, focus ring มองเห็นชัด, keyboard navigable ทุก action
- **Thai-first typography** — Sarabun เป็น default, body text ≥ 14px (Thai glyph ต้องการขนาดมากกว่า Latin ≥ 12px), ไม่ใช้ font-weight 300 ใต้ขนาด 16px (Thai stroke จะแหว่ง)
- **No motion gating** — ไม่บังคับให้รอ animation จบถึงคลิกได้ + ใส่ `prefers-reduced-motion` ให้ทุก transition ที่ใส่
- ไม่มี requirement พิเศษสำหรับผู้สูงอายุ/สายตา แต่ default ต้องผ่าน AA สำหรับคนทำงาน 6-8 ชั่วโมงต่อวัน
