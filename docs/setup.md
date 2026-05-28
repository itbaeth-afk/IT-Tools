# IT Asset Sync — คู่มือติดตั้ง

## Phase 1: ฝั่ง Server (Google Sheet + Apps Script)

### 1. สร้าง Google Sheet

1. เข้า https://sheets.google.com แล้วสร้างชีตเปล่าใหม่
2. เปลี่ยนชื่อไฟล์เป็น `IT Asset Inventory`
3. คัดลอก Sheet ID จาก URL ซึ่งอยู่ระหว่าง `/d/` กับ `/edit`:
   ```
   https://docs.google.com/spreadsheets/d/<SHEET_ID>/edit
   ```

### 2. วางโค้ด Apps Script

1. ในชีตเดียวกัน คลิก **ส่วนขยาย → Apps Script** (Extensions → Apps Script)
2. ลบโค้ด `function myFunction()` ที่มีอยู่ตั้งต้น
3. เปิดไฟล์ `server/AppsScript.gs` ในโปรเจกต์นี้ คัดลอกทั้งหมด
4. วางลงในหน้า Apps Script editor
5. แก้ไขค่าคงที่ 2 ตัวด้านบนของโค้ด:
   ```javascript
   const SHEET_ID = 'paste_your_sheet_id_here';
   const SECRET_TOKEN = 'generate_a_long_random_string_at_least_32_chars';
   ```
   **เคล็ดลับ:** สุ่ม token ด้วย PowerShell:
   ```powershell
   -join ((48..57) + (65..90) + (97..122) | Get-Random -Count 48 | ForEach-Object { [char]$_ })
   ```
6. กดบันทึก (Ctrl+S)

### 3. สร้างแท็บใน Sheet อัตโนมัติ

1. ในหน้า Apps Script editor เลือกฟังก์ชัน `setupSheets` จาก dropdown
2. คลิก **เรียกใช้** (Run) แล้วอนุญาตสิทธิ์ที่ Google ขอ (ระบบต้องเข้าถึงชีต)
3. กลับมาที่ชีต จะเห็นแท็บใหม่: `Assets`, `Departments`, `Antiviruses`

### 4. Deploy เป็น Web App

1. คลิก **ทำให้ใช้งานได้ → การทำให้ใช้งานได้ใหม่** (Deploy → New deployment)
2. คลิกไอคอนเฟือง เลือก **เว็บแอป** (Web app)
3. ตั้งค่า:
   - **คำอธิบาย (Description):** `IT Asset Sync v1`
   - **ทำงานในฐานะ (Execute as):** *ฉัน (บัญชีคุณเอง)*
   - **ใครเข้าถึงได้ (Who has access):** *ทุกคน (Anyone)*
     > ต้องตั้งเป็น "ทุกคน" เพื่อให้เครื่อง user เรียก API ได้โดยไม่ต้อง login Google การยืนยันตัวตนจะใช้ SECRET_TOKEN แทน
4. คลิก **ทำให้ใช้งานได้** (Deploy) แล้วยืนยันสิทธิ์ที่ขอ
5. **คัดลอก URL ของ Web App** จะหน้าตาแบบนี้:
   ```
   https://script.google.com/macros/s/AKfycby.../exec
   ```

> เมื่อแก้โค้ด Apps Script ต้อง redeploy ใหม่ทุกครั้ง โดยไปที่ **ทำให้ใช้งานได้ → จัดการการทำให้ใช้งานได้** (Deploy → Manage deployments) → ดินสอ (Edit) → **เวอร์ชัน: เวอร์ชันใหม่ (New version)** → Deploy แบบนี้ URL จะคงเดิม

---

## Phase 2: ฝั่ง Client (.exe)

### 1. ตั้งค่า

มี 2 วิธี:

**วิธี A — ตั้งค่าตอน build** (แนะนำสำหรับการแจกหลายๆ เครื่อง)

แก้ไข `client/config.json`:

```json
{
  "webAppUrl": "https://script.google.com/macros/s/.../exec",
  "token": "the_same_long_random_string_as_in_AppsScript.gs",
  "defaultEmailDomain": "baethai.com"
}
```

`defaultEmailDomain` ใช้สำหรับ auto-complete ช่อง Email — เมื่อ user พิมพ์ `@` ระบบจะเติมโดเมนต่อให้ทันทีพร้อมเลือก (selected) ไว้ ผู้ใช้กด Tab เพื่อเก็บค่านี้ หรือพิมพ์ใหม่ทับได้เลย

หลังจากนั้นรัน `build.ps1` ค่า config จะถูกฝังเข้าไปใน .exe ผู้ใช้ปลายทางไม่ต้องตั้งค่าอะไรเพิ่ม

**วิธี B — ตั้งค่าผ่านหน้า Settings ตอนรัน**

รัน .exe โดยไม่มี config ก่อน เปิดหน้า **Settings** → คลิก **Edit** → ใส่ URL, Token, โดเมน → คลิก **Save** ข้อมูลจะถูกเก็บที่ `%APPDATA%\ITAssetSync\config.json` (แยกต่อ user) หน้า Settings ยังแสดงโค้ด Apps Script พร้อมปุ่ม **Copy** ให้กดคัดลอกไปวางใน Google Apps Script editor ได้เลย

### 2. ทดสอบใน PowerShell ก่อน

ก่อน build เป็น .exe ให้ลองรันสคริปต์ตรงๆ เพื่อตรวจสอบว่าทุกอย่างใช้งานได้:

```powershell
cd d:\Project-Ai\IT-Tools\client
powershell -ExecutionPolicy Bypass -File .\ITAssetSync.ps1
```

หน้าต่าง GUI จะเปิดขึ้นพร้อมข้อมูล PC ที่ดึงมาให้แล้ว ลอง:
- เพิ่ม Department ใหม่
- เพิ่ม Anti Virus ใหม่
- เลือกวันหมดอายุ
- พิมพ์ Email โดยใส่ `@` แล้วดูว่าโดเมน auto-complete ขึ้นมาไหม
- กดปุ่ม **Send to Google Sheet**

จากนั้นเช็คในชีต `Assets` จะมีแถวใหม่ขึ้น และตัวเลือกใหม่จะอยู่ใน `Departments` / `Antiviruses`

### 3. Build เป็น .exe

```powershell
cd d:\Project-Ai\IT-Tools\client
powershell -ExecutionPolicy Bypass -File .\build.ps1
```

ผลที่ได้คือ `ITAssetSync.exe` (~50 KB) มี config ฝังในตัว เป็นไฟล์เดียวพกพาได้

### 4. แจกจ่ายไปยัง 50 เครื่อง

แค่ copy `ITAssetSync.exe` ไปที่เครื่อง user แล้วให้ดับเบิลคลิก ทางเลือก:
- วางบน network drive ที่แชร์ไว้: `\\server\IT$\ITAssetSync.exe`
- ส่งทาง Email/Teams/USB
- Push ด้วย GPO/SCCM เป็น scheduled task (เช่นรันทุกเดือน)

### 5. ดูข้อมูลใน AppSheet

1. เข้า https://www.appsheet.com → Create app → From Google Sheet
2. เลือกชีต `IT Asset Inventory`
3. AppSheet จะตรวจจับคอลัมน์ให้อัตโนมัติ ตั้งให้ `SerialNumber` เป็น **Key** ของตาราง `Assets`
4. สร้าง view ที่ต้องการ เช่น: All Assets, By Department, AV ใกล้หมดอายุ (filter: `AVExpireDate < TODAY() + 30`)

---

## แก้ปัญหา (Troubleshooting)

| ปัญหา | สาเหตุ / วิธีแก้ |
|---|---|
| `Unauthorized` | Token ใน `config.json` ไม่ตรงกับ `SECRET_TOKEN` ใน Apps Script |
| `Cannot reach Web App` | Web App ไม่ได้ deploy เป็น "ทุกคน" หรือ firewall บล็อก `script.google.com` |
| Antivirus block ไฟล์ `.exe` | เพิ่มเข้า exclusion list ของ AV หรือคลิกขวา → Properties → Unblock ไฟล์ที่ build ด้วย PS2EXE บางครั้งโดน false-positive ถ้าโดนบ่อย ส่ง hash ให้ AV vendor ทำ whitelist |
| ตอบกลับเป็น HTML แทน JSON | Apps Script มี error เปิด editor → ดู → การดำเนินการ (Executions) เพื่อดู log |
| เครื่องเดียวสร้างหลายแถว | Serial ของเมนบอร์ดคืนค่าเป็น `"Default string"` ฯลฯ สคริปต์จะ fallback ไปใช้ UUID แต่ถ้าทั้งคู่อ่านไม่ได้จะไม่มี key ที่นิ่ง |
| Sheet permission error หลังแก้โค้ด Apps Script | ต้อง redeploy ใหม่หลังแก้โค้ดครั้งแรก คลิก Deploy → Manage deployments → New version |
| ใส่ Email แล้ว `@` ไม่เด้งโดเมนขึ้น | ยังไม่ได้ตั้ง `defaultEmailDomain` ใน config หรือใน Settings dialog |

---

## โครงสร้างข้อมูล (Data Model)

### `Assets` (หนึ่งแถว = หนึ่ง PC)

| คอลัมน์ | ที่มา | ชนิด |
|---|---|---|
| SerialNumber | BIOS / เมนบอร์ด (fallback UUID) | text (key) |
| PCName | `$env:COMPUTERNAME` | text |
| User | user กรอกเอง | text |
| Department | dropdown | text |
| Email | user กรอกเอง (autocomplete จากค่าเก่า + โดเมนที่ตั้งไว้) | text |
| Phone | user กรอกเอง | text |
| Mainboard | `Win32_BaseBoard` (ผู้ผลิต + รุ่น) | text |
| BIOSVersion | `Win32_BIOS` (version + วันที่ release) | text |
| CPU | `Win32_Processor` | text |
| GPU | `Win32_VideoController` (รวมเข้าด้วยกันถ้ามีหลายตัว) | text |
| RAM | รวมความจุของทุก slot เป็น GB | text |
| RAMSlots | slot ที่ใช้ / slot ทั้งหมด | text |
| Storage | ชนิด + ขนาดของ system drive | text |
| OS | edition + bitness ของ Windows | text |
| OSBuild | build number ของ Windows | text |
| WindowsActivation | `SoftwareLicensingProduct.LicenseStatus` (Activated / Unlicensed / …) | text |
| Antivirus | dropdown | text |
| AVExpireDate | DateTimePicker (yyyy-MM-dd) | date |
| LastSync | auto | datetime |

### `Departments` / `Antiviruses`

| คอลัมน์ | หมายเหตุ |
|---|---|
| Name | unique ไม่สนใจตัวพิมพ์เล็ก-ใหญ่ |
| CreatedAt | auto-timestamp |

---

## Phase 2 (วางแผนไว้): ใบแจ้งซ่อม

จะเพิ่มแท็บ `RepairTickets` แยก มีคอลัมน์: `TicketID`, `SerialNumber`, `ReportedBy`, `Issue`, `Status`, `OpenedAt`, `ClosedAt` ทำฟอร์มใน AppSheet ให้ user เลือกเครื่องจากตาราง `Assets` แล้วระบบจะเติมข้อมูลเครื่องอัตโนมัติ พร้อม template สำหรับปริ้นใบแจ้งซ่อม
