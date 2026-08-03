# วิเคราะห์ Error: "The property 'Text' cannot be found on this object"

## สรุปสั้น

Error นี้เกิดจาก **2 บั๊กใน v4.8** (เวอร์ชันที่กำลังใช้งาน) ซึ่ง **ถูกแก้แล้วใน v5.0** (โค้ดปัจจุบัน)

---

## ต้นเหตุของ Error

### บั๊ก 1: เรียก `Start-DOModeJob` ผิดพารามิเตอร์

ใน v4.8 บรรทัด 2844:
```powershell
# ❌ v4.8 — เรียกผิดทั้ง parameter name และค่า
$batchState.DOJob = Start-DOModeJob -TargetMode $targetDO -OnComplete $onDODone
```

แต่ฟังก์ชัน `Start-DOModeJob` รับ parameter แบบนี้:
```powershell
param(
    [string]$ModeName,              # ← ต้องเป็น 'CdnOnly' หรือ 'Internet'
    [System.Windows.Forms.ProgressBar]$ProgressBar,  # ← ไม่ได้ส่งเลย!
    [System.Windows.Forms.Label]$StatusLabel,         # ← ไม่ได้ส่งเลย!
    [scriptblock]$OnComplete
)
```

**ปัญหา:**
| ปัญหา | รายละเอียด |
|-------|-----------|
| ชื่อ parameter ผิด | `-TargetMode` → แต่จริงๆ คือ `-ModeName` |
| ค่าผิดชนิด | ส่ง `0`/`3` (int) → แต่ต้องเป็น `'CdnOnly'`/`'Internet'` (string) |
| **ไม่ส่ง `-ProgressBar`** | `$ProgressBar` จึงเป็น `$null` |
| **ไม่ส่ง `-StatusLabel`** | `$StatusLabel` จึงเป็น `$null` |

เมื่อ `$StatusLabel` เป็น `$null` → บรรทัด 1737:
```powershell
$StatusLabel.Text = 'ข้อ 2) กำลังตั้งค่า Delivery Optimization...'
#            ^^^^
# $null ไม่มี property .Text → โยน error ตรงนี้!
```

> [!IMPORTANT]
> **Error นี้เกิดเฉพาะเมื่อ ✅ ติ๊ก "Delivery Optimization" (cb2) แล้วกด Apply**

### บั๊ก 2: `.GetNewClosure()` ไม่จับตัวแปรใน `Add_Click` delegate

ใน v4.8 `$continueAfterDO` (ฟังก์ชันต่อเนื่องที่ทำ items 5-9) ถูกสร้างด้วย `.GetNewClosure()` **ตรงภายใน** `Add_Click` delegate:

```powershell
$t2.BtnApply.Add_Click({
    ...
    $continueAfterDO = {
        # อ้างถึง $cb5, $cb6, $cb7, $t2, $rbHk1, $cbTZ, ฯลฯ
        if ($cb5.Checked) { ... }      # ← $cb5 = $null!
        if ($cb6.Checked) { ... }      # ← $cb6 = $null!
        ...
    }.GetNewClosure()                  # ← GetNewClosure() ใน delegate = จับค่าไม่ได้!
    ...
})
```

> [!WARNING]
> **ผลลัพธ์:** items 5, 6, 7, 8, 9 ทั้งหมด **ถูกข้ามเงียบๆ** เพราะ `$null.Checked` = `$null` = falsy → ไม่เข้า if block ใดเลย → dialog ปิดโดยไม่ทำอะไร

---

## ฟีเจอร์ "ไม่ต้อง Restart" ใช้งานได้จริงหรือไม่? (v4.8)

| ข้อ | ฟีเจอร์ | ผลลัพธ์ | สาเหตุ |
|-----|---------|---------|--------|
| 2 | Delivery Optimization | ❌ **Crash** | `Start-DOModeJob` ได้รับ `$StatusLabel = $null` → error "Text not found" |
| 5 | Switch Input Language Hotkey | ❌ **ข้ามเงียบ** | `$cb5 = $null` (closure bug) → `if ($cb5.Checked)` = false |
| 6 | Time Zone | ❌ **ข้ามเงียบ** | `$cb6 = $null` (closure bug) → ข้ามเหมือนกัน |
| 7 | ตั้งรหัสผ่านบัญชี | ❌ **ข้ามเงียบ** | `$cb7 = $null` (closure bug) → ข้ามเหมือนกัน |
| 8 | อัปเดต winget | ❌ **ข้ามเงียบ** | `$cb8 = $null` (closure bug) → ข้ามเหมือนกัน |
| 9 | Windows Update | ❌ **ข้ามเงียบ** | `$cb9 = $null` (closure bug) → ข้ามเหมือนกัน |

> [!CAUTION]
> **สรุป: ฟีเจอร์ทั้งหมดในแท็บ "ไม่ต้อง Restart" ไม่ทำงาน** — ข้อ 2 crash, ข้อ 5-9 ถูกข้ามเงียบ (dialog ปิดไม่มี error แต่ไม่ได้เปลี่ยนอะไร)

---

## สถานะใน v5.0 (โค้ดปัจจุบัน) — แก้แล้ว ✅

ทั้ง 2 บั๊กถูกแก้ตั้งแต่ commit `4c0fbcb` (WinForms→WPF migration):

1. **`Start-DOModeJob` เรียกถูกต้อง:**
   ```powershell
   # ✅ v5.0 — parameter ถูก, ค่าถูก, ส่งครบ
   Start-DOModeJob -ModeName $targetDOName -ProgressBar $t2Progress -StatusLabel $t2Status -OnComplete $onDODone
   ```

2. **ใช้ factory function แทน inline `.GetNewClosure()`:**
   ```powershell
   # ✅ v5.0 — สร้าง closure ใน factory function (ไม่ใช่ใน Add_Click delegate)
   $continueAfterDO = New-Tab2Continuation -Ctx $tab2Ctx
   ```
   `$tab2Ctx` เก็บ reference ไปยัง `$cb5`, `$cb6`, `$cb7`, ฯลฯ ทั้งหมด → closure จับค่าได้ถูกต้อง

---

## แนวทางแก้ไข

**ไม่ต้องแก้โค้ดเพิ่มเติม** — บิลด์ใหม่จากโค้ด v5.0 ปัจจุบันแล้วอัปเดต `.exe` ที่ user ใช้ก็พอ

```powershell
cd client
pwsh -ExecutionPolicy Bypass -File .\build.ps1
# แจกจ่าย output\ITAssetSync.exe ตัวใหม่
```
