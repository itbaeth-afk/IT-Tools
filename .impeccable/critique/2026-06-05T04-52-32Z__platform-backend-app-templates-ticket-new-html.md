---
target: platform/backend/app/templates/ticket_new.html
total_score: 38
p0_count: 0
p1_count: 0
timestamp: 2026-06-05T04-52-32Z
slug: platform-backend-app-templates-ticket-new-html
---
# Round 3 Critique — `ticket_new.html` (commit `957621f`)

## Design Health Score

| # | Heuristic | R1 | R2 | R3 | Δ R2→R3 | Key Issue |
|---|---|---:|---:|---:|---:|---|
| 1 | Visibility of System Status | 3 | 3 | 3 | — | Reporter typeahead ยังไม่มี "Searching…" tick ระหว่าง 180ms debounce. Asset list มี "กำลังโหลด…" (`:294`) — partial. Capped 3 จนกว่าจะใส่ search-in-flight indicator |
| 2 | Match System / Real World | 3 | 4 | 4 | — | At ceiling. Per-section colours add semantic match แต่บน heuristic เดียวไม่ pop ขึ้น 5 |
| 3 | User Control & Freedom | 2 | 3 | **4** | **+1** | Dirty-form guard ปิด trap "phone-call admin เสีย 90s". Escape ปิด dropdown. Free-text empty state. ยังไม่มี "save & create another" |
| 4 | Consistency & Standards | 3 | 4 | 4 | — | d-none utility + Bootstrap-compat validation. Held back from 5 โดย token regression (P2-NEW) |
| 5 | Error Prevention | 1 | 4 | 4 | — | At ceiling. reportValidity() ตัด ~500ms loop แต่ไม่ prevent error class ใหม่ |
| 6 | Recognition Rather Than Recall | 3 | 4 | 4 | — | Stable. Per-section colour เพิ่ม dose เล็ก |
| 7 | Flexibility & Efficiency | 2 | 3 | **4** | **+1** | Home/End/PageUp/PageDown ปิด W3C combobox contract. reportValidity+requestSubmit pair = real efficiency. ยังไม่มี "save & create another" — = score-5 unlock |
| 8 | Aesthetic & Minimalist | 3 | 4 | 4 | — | ลบ "วันที่แจ้ง" = win แต่ already 4. Per-section accents = additive ไม่ลด minimalist เพราะ 3px |
| 9 | Error Recovery | 1 | 3 | **4** | **+1** | aria-describedby ให้ SR ได้ยิน *เหตุผล* invalid. Dirty-form guard recover จาก "เผลอกด cancel". Real surface improvement |
| 10 | Help & Documentation | 1 | 3 | 3 | — | ไม่มี ? icon / SOP link / F-IT-01 reference. Capped 3 |
| **Total** | | **22** | **35** | **38** | **+3** | **Excellent (high)** |

**Score 38/40 — Excellent.** Heuristics 1 + 10 (Visibility + Help) ติด 3 เพราะ need additional capability ไม่ใช่แค่ polish

## Anti-Patterns Verdict

**LLM**: AI-slop budget at floor. Per-section accent stripes (sky/amber/red) **earned, not over-coloured** — 3px width = discipline brake, colour = information-bearing not flourish. Round 2's "Linear/Stripe-shaped flourish" tell → ตอนนี้ semantic signal: identity/issue/urgency

**Deterministic scan**: 1 hit — `base.html:14` Sarabun single-font (false positive — product register + Thai-first project)

## Fix Verification Table (Round 2 items)

| # | R2 Issue | Status | Evidence |
|---|---|---|---|
| P2-1 | Ctrl+Enter bypasses validation | ✅ | `:402-409` Ctrl+Enter calls `reportValidity()` first; `:414-421` belt-and-braces on regular submit too |
| P2-2 | aria-describedby missing | ✅ | reporter `:41`, description `:129`, due-date `:160`. Conditional appends only when error exists |
| P2-3 | "ยกเลิก" no dirty-form guard | ✅ | `data-cancel` on 2 links + `beforeunload` `:428-430` + click confirm `:431-437` + formDirty reset บน submit `:420` |
| P3 | aNote.focus() silent | ✅ | `aria-live="polite"` `:86` + `aria-label` `:89` |
| Minor 1 | inline display:none → d-none | ✅ | asset-note `:85` + due-col `:154`. Zero inline `display` หลงเหลือ |
| Minor 2 | Home/End/PageUp/PageDown | ✅ | All 4 wired `:330-341`. PageDown jumps 5 (sensible for 20-cap) |
| Minor 3 | "วันที่แจ้ง (บันทึกอัตโนมัติ)" | ✅ | ลบเลย เหลือ 0 matches |
| Minor 4 | Per-section accent stripe | ⚠ | Wired แต่ undefined token names (P2-NEW) |

**7/7 issues addressed visually, 1 token-discipline regression**

## New Issues (Round 3)

### [P2-NEW] CSS token discipline regression
- **Where**: `app.css:804-805` `var(--state-stalled, #f59e0b)` + `var(--state-danger, #ef4444)`
- **Why**: Token block `:36-45` defines `--state-stalled-500/-700` + `--state-danger-500/-700`. Unsuffixed names **never declared**. Fallback hex renders (no visual break) แต่:
  1. แก้ `--state-stalled-500` ภายหลังไม่ update legend stripe → silent token drift
  2. Violates contract "templates/CSS never inline hex" `:6-9`
  3. Call sites อื่น `:265,269,277,293,304` ใช้ `--state-stalled-500` ถูกต้อง
- **Fix**: 2 บรรทัด — change `var(--state-stalled, #f59e0b)` → `var(--state-stalled-500)`, same for danger. ไม่ต้อง fallback hex
- **Command**: `/impeccable polish` (2-line fix)

### [P3-NEW] `aria-describedby=""` on clean GET (due-date)
- **Where**: `ticket_new.html:160` — `aria-describedby="{% if 'due_date' in fe %}t-due-err{% endif %}"`
- **Why**: GET ปกติ render `aria-describedby=""` — invalid ARIA. SR ปกติ ignore แต่ technically invalid. reporter `:41` + description `:129` มี help id เสมอ → never empty
- **Fix**: wrap whole attribute conditional: `{% if 'due_date' in fe %}aria-describedby="t-due-err"{% endif %}`

### [Minor] formDirty false-positive on first char
- พิมพ์ 1 ตัวอักษรแล้วกด ยกเลิก → confirm prompt. ราคาน้อย แต่ teach admin dismiss reflexively → weaken guard สำหรับ real case
- Optional fix: gate ที่ > 5 chars หรือ accept as cheap insurance

### [Minor] Free-text confirmation reset doesn't fire input event
- `:361-369` programmatic `nameH.value = inp.value` → ไม่ fire input event บน hidden field. ค่า typed reflect ใน formDirty แล้ว net behaviour correct. Edge case ไม่ต้อง fix

**No P0. No P1.**

## Cognitive Load (0/8 failures, ceiling)

All 8 checks pass — chunking, required-distinct, inline help, no irrelevant fields, dominant CTA, noun labels, eye-anchor per section, placeholders are examples

## Persona Update

**Alex** — Ctrl+Enter ✅, Home/End ✅, recent-chips + save-and-create-another ✗ remaining (Excellent → Outstanding unlock)

**Sam** — aria-describedby ✅, aria-live ✅. New finding: aria-describedby="" on clean GET (P3-NEW minor lint). 0 real red flags

**Phone-call admin** — Dirty-form guard ✅. Recent-reporters chips ✗ still missing (the 1 outstanding accelerator). Net win

## Not Addressable in This Template Alone

Real gaps but cross-cutting:
1. **"Save and create another"** — needs web.py `?next=new` redirect + second submit button
2. **Recent-employees chips** — needs `/api/employees/recent?user_id={admin}` + session-scoped MRU store
3. **Search-in-flight indicator** — could land here แต่ inline spinner ใน typeahead เสี่ยง AI-slop tell ถ้าทำผิด
4. **Help / SOP link** — needs `?` icon → modal กับ F-IT-01 procedure text. Modal markup ที่ `base.html` partials
5. **AJAX submit + spinner reset** — submit-guard `base.html:107-114` พึ่ง full page reload. AJAX-ify ต้อง rework ทั้ง guard

## Provocative Questions

1. **Per-section accent: semantic work หรือ pattern-matching?** State-danger สำหรับ urgency-section legend prime admin ให้รู้สึก emergency ก่อนเลือก "ปกติ" หรือ "ด่วน" หรือเปล่า? Single-hue gradient (sky-light/sky/sky-deep) อาจ honest กว่า

2. **Dirty-form guard honest leaving แต่โกหก saving** — กด บันทึก สำเร็จ → `formDirty=false` ก่อน server response. ถ้า 400 stays false (no input re-fired) → admin click ยกเลิก → no prompt → real data loss possible. Worth re-arming formDirty=true หลัง 400 re-render? (จริงๆ page server-re-renders → JS reinit → formDirty=false default. Admin ต้อง touch field re-arm. Net OK ใน practice)

3. **At 38/40, marginal cost of 40 = "save and create another" + "recent chips" — ทั้งคู่เป็น routes-level work.** Right call to stop ที่ 38 + `TODO(impeccable-40)` comment? Diminishing returns curve บอกใช่ — heuristic 1 + 10 cap moved ต้อง backend coupling
