---
target: platform/backend/app/templates/ticket_new.html
total_score: 35
p0_count: 0
p1_count: 0
timestamp: 2026-06-02T06-04-34Z
slug: platform-backend-app-templates-ticket-new-html
---
# Design Re-Critique — `ticket_new.html` (post-refactor `323ad04`)

## Design Health Score

| # | Heuristic | Prev | Now | Δ | Key Issue |
|---|---|---|---|---|---|
| 1 | Visibility of System Status | 3 | 3 | — | Typeahead ยังไม่มี "Searching…" affordance ระหว่าง 180ms debounce |
| 2 | Match System / Real World | 3 | 4 | +1 | Conditional due-date เลิก paper-form contradiction; category examples พูดภาษาแอดมินจริง |
| 3 | User Control & Freedom | 2 | 3 | +1 | Clearing reporter input รีเซ็ต hidden id แล้ว; Escape ปิด dropdown. ยังไม่มี "save and create another" / "clear all" |
| 4 | Consistency & Standards | 3 | 4 | +1 | Magic number → `.form-narrow`; `.is-invalid` / `.invalid-feedback` ตาม Bootstrap. เหลือ inline `display:none` 2 จุด |
| 5 | Error Prevention | 1 | 4 | **+3** | required + minlength + min-date + server defence-in-depth — landed |
| 6 | Recognition Rather Than Recall | 3 | 4 | +1 | Category examples inline; form-help captions แทน placeholder ที่หายไปตอนพิมพ์ |
| 7 | Flexibility & Efficiency | 2 | 3 | +1 | Typeahead keyboard nav + Ctrl+Enter. ยังไม่มี recent-employees chips / save-and-create-another |
| 8 | Aesthetic & Minimalist | 3 | 4 | +1 | Fieldset chunking + ลบ readonly date column + conditional due-date |
| 9 | Error Recovery | 1 | 3 | **+2** | Server re-render + form_values preservation + warning banner |
| 10 | Help & Documentation | 1 | 3 | **+2** | form-help captions + category examples + Ctrl+Enter hint. ยังไม่มี `?` icon / F-IT-01 link |
| **Total** | | **22/40** | **35/40** | **+13** | **Excellent** |

## Anti-Patterns Verdict

**LLM assessment**: AI-slop reduced จาก "mild AI-shaped" → "competent product form with 2 faint tells":
1. `legend::before` 3px accent stripe (`app.css:791-799`) — Linear/Stripe-shaped flourish. ดีในระดับ "designed by someone deliberate" แต่เป็น tell มี signal
2. Error banner copy "ข้อมูลที่พิมพ์ไว้ยังอยู่ครบ" cadence faintly polished. Native admin อาจเขียน curt "ลองอีกครั้ง". Borderline

**Fieldset chunking**: legends เป็น 3 nouns สั้น (ผู้แจ้ง / ปัญหา / ความเร่งด่วน) — ไม่ใช่ preachy headers. Real product copy ✓
**Inline category examples**: Code-switch Thai-English protocol nouns ที่ Thai IT speak จริง — ไม่ใช่ ChatGPT-translated ✓
**ARIA**: W3C combobox spec ทำตามจริง — `role="combobox"/"listbox"/"option"`, `aria-expanded`/`aria-activedescendant`/`aria-selected` ครบ ไม่ใช่ aria-label sprinkle ✓

**Deterministic scan**: 1 hit เดียว — `base.html:14` single-font (Sarabun). **False positive** (product register + Thai-first project). `transition: width` หายแล้ว (P3 จาก round ก่อนหน้า fix แล้ว ยืนยัน)

## Overall Impression

Textbook refactor. P0/P1/P2 จากรอบก่อนหน้าครบทุก issue + 6 minor — verifiable แบบ file:line cite ทุกข้อ. +13 score เป็น **Excellent** band (36-40)... well, 35 อยู่ในขอบ Good แต่ค่อนไป Excellent. มี 2 P2 ใหม่ (Ctrl+Enter validation bypass + aria-describedby missing) เป็น polish layer ไม่ใช่ foundation crack.

## What's Working (post-refactor strengths)

1. **Server re-render contract สะอาด** — `form_values or {}` + `form_errors or {}` fallback บน `:5-6` → template เดียวรองรับทั้ง GET กับ post-400 ไม่ duplicate. `fv.priority != 'high'` ที่ `:154` keep state สำหรับ conditional column ผ่าน round-trip
2. **W3C combobox ARIA done by the book** — `aria-controls`→listbox id, `aria-activedescendant`→option id, `aria-expanded` toggled, options มี `role="option"`+`aria-selected`. Sam screen reader ใช้งานได้จริง
3. **CSS dual-trigger validation** — `.invalid-feedback` selector chain ที่ `app.css:821-825` รับทั้ง `was-validated` (browser-driven) + `.is-invalid` (server-driven) → same visual

## Fix Verification Table

| # | Previous Issue | Status | Evidence |
|---|---|---|---|
| P0 | No validation | ✅ Fixed | `ticket_new.html:34` `required`; `:128` `minlength="10"`; `web.py:1394-1418` server validation + 400 re-render. `parse_date('')` returns None safely |
| P1 | No keyboard nav | ✅ Fixed | `:318-337` ArrowDown/Up/Enter/Escape; `:218-221` `aria-activedescendant`; full combobox ARIA |
| P1 | 8 sections = wall | ✅ Fixed | 3 `<fieldset>` `:27,77,137` + `.form-section + .form-section` hairline. No nested cards |
| P1 | Due-date always visible | ✅ Mostly fixed | Column hidden + JS toggle (`:153,376-382`); label "ต้องเสร็จภายในวันที่" `:155`. Minor: inline `display:none` (ไม่ใช่ utility class) |
| P2 | No category examples | ✅ Fixed | `:97-108` cat_examples dict; rendered `<small class="form-help">` per radio. Natural Thai |
| P3 | `transition: width` | ✅ Fixed | Out of this file's scope แต่ confirmed `app.css` updated to `transform: scaleX` |
| Minor 1 | Magic max-width | ✅ Fixed | `.form-narrow` utility `app.css:769` |
| Minor 2 | `cat-hardware` default checked | ✅ Fixed | `:113` เลือกตาม `fv.category` เท่านั้น ไม่มี hard default |
| Minor 3 | Readonly date column | ✅ Fixed | `<small>` ที่ `:71` (ไม่กิน column แล้ว) |
| Minor 4 | Placeholder = instruction | ✅ Fixed | Behavior contract ย้ายเป็น `<small class="form-help">` `:130` |
| Minor 5 | Empty state no CTA | ✅ Fixed | "บันทึกเป็นชื่ออิสระ" `:242-246` + wired `:345-354` |
| Minor 6 | Width transition jank | ✅ Fixed | `transform: scaleX` ใน app.css |

**Score: 12/12 issues addressed.**

## Priority Issues (new round)

### [P2] Ctrl+Enter bypasses HTML5 validation tooltip
- **Why**: `:386-392` calls `form.requestSubmit()`. Form has `novalidate` `:24`, so Ctrl+Enter บนช่องว่างจะ submit ตรง → server roundtrip → ค่อย render error → admin เสีย ~500ms vs native tooltip ทันที
- **Fix**: ก่อน `requestSubmit()` เรียก `if (!form.reportValidity()) return;` — กระตุ้น native tooltip แทน
- **Command**: `/impeccable polish`

### [P2] `<div class="invalid-feedback">` ขาด `aria-describedby` link จาก input
- **Why**: Screen reader อ่าน field เป็น "invalid" แต่ไม่อ่านสาเหตุ. Sam ได้ยินว่าผิด ไม่รู้ผิดอะไร
- **Fix**: `<input ... aria-describedby="t-desc-err">` + `<div class="invalid-feedback" id="t-desc-err">...`
- **Command**: `/impeccable harden`

### [P2] "ยกเลิก" link ไม่มี dirty-form guard
- **Why**: `<a href="/tickets">` `:167` ไม่มี `beforeunload` listener. Admin พิมพ์ phone-call transcript 90s + เผลอกด → หายเงียบ. Issue เดิมจริง แต่หลัง polish ทั้งฟอร์ม จุดนี้เด่นขึ้น
- **Fix**: `window.addEventListener('beforeunload', ...)` + เช็คว่าฟอร์ม dirty
- **Command**: `/impeccable harden`

### [P3] Asset-note `aNote.focus()` jump ไม่ announce
- **Where**: `:366`. เลือก "อื่น ๆ" → focus กระโดด, screen reader ไม่รู้ field ใหม่
- **Fix**: `aria-live="polite"` บน asset-note container หรือ self-announce `aria-label`

### No new P0. No P1. ทุก P0/P1 round ก่อนหน้า addressed.

## Cognitive Load Re-Check (0/8 failures, was 4/8)

| # | Check | Pass |
|---|---|---|
| 1 | Form chunked into ≤4 sections + visible boundaries | ✓ |
| 2 | Required fields visually distinct (asterisk + invalid) | ✓ |
| 3 | Inline help at field, not separate block | ✓ |
| 4 | No irrelevant always-visible fields | ✓ |
| 5 | Primary CTA dominant + keyboard-reachable | ✓ |
| 6 | Field labels are nouns | ✓ |
| 7 | One eye-anchor per section | ✓ |
| 8 | Placeholders are examples, not instructions | ✓ |

## Persona Re-Check

**Alex (Power User)**:
- Keyboard nav: ✓ Fixed
- Ctrl+Enter: ✓ Wired (caveat: native validation bypass — P2)
- `hardware` stale default: ✓ Fixed
- "Save and create another": ✗ Still missing
- **New red flag**: Ctrl+Enter บน blank → full server roundtrip vs instant client feedback

**Sam (Accessibility)**:
- Combobox ARIA: ✓ Real W3C pattern
- Free-text confirmation: ✓ Fixed
- `aria-describedby` linking error → input: ✗ Missing (P2)
- `aNote.focus()` jump: ✗ Still no announce (P3)

**Phone-call admin (filing while caller is on line)**:
- Conditional due-date: ✓ ลบ "ทำไงดีกับช่องนี้" pause
- Category examples inline: ✓ Faster decision
- Free-text reporter affordance: ✓ Closes ambiguity loop
- Description ยังอยู่ล่าง: ⚠ Unaddressed แต่ section จบที่ description = อยู่ใน visual frame สุดท้ายแล้ว
- Recent-reporters chips: ✗ Still missing
- **Net improvement**: Significant

## Minor Observations

1. **2 inline `display:none`** (`:87,154`) — same anti-pattern เคย fix แล้วสำหรับ `max-width`. Promote เป็น `.is-hidden` utility หรือ `classList.toggle('d-none', ...)` แทน
2. **`setHighlight(list.length ? 0 : -1)` ที่ `:260`** — default index 0 → ArrowDown ลง index 1 ก่อน. Power user friction เล็ก
3. **W3C combobox spec มี Home/End/PageUp/PageDown** — list capped 20 รายการ functionally redundant แต่ contract บอกให้ honor. 4 บรรทัด JS
4. **`:71` "วันที่แจ้ง … (บันทึกอัตโนมัติ)"** เป็น col-12 ลอยใน section ผู้แจ้ง. ย้ายไป page-header `actions` slot อาจสะอาดกว่า
5. **`legend::before` accent stripe เป็นสี `--accent-sky` เหมือนกัน 3 sections** — เปลี่ยนเป็น 3 สีตามความหมาย (sky/mint/amber) ขับ chunking ขึ้นเป็น "นี่คือ priority section" โดยไม่ต้องเพิ่ม text label

## Provocative Questions

1. **W3C combobox spec มี Home/End/PageUp/PageDown** — 4 บรรทัด JS เพื่อ honor contract เต็ม. คุ้มไหม สำหรับ list ที่ capped 20?
2. **3 sections accent stripe สีเดียวกัน** — แตกเป็น 3 สีจะ push chunking → "priority section" คือ amber, ปัญหา section คือ red, ผู้แจ้ง คือ sky → ขับ over-color หรือเพิ่ม clarity?
3. **Server return 400 + re-render** — submit-guard reset ทำงานเพราะ full page reload. ถ้า future ย้ายเป็น fetch-based submit guard reset path ต้องทำใหม่. AJAX-ify form นี้คุ้มไหม?
