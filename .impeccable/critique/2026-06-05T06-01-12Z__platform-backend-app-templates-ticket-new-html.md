---
target: platform/backend/app/templates/ticket_new.html
total_score: 40
p0_count: 0
p1_count: 0
timestamp: 2026-06-05T06-01-12Z
slug: platform-backend-app-templates-ticket-new-html
---
# Round 4 Critique — `ticket_new.html` (commit `9149245`)

## Design Health Score

| # | Heuristic | R1 | R2 | R3 | R4 | Δ R3→R4 | Key Issue |
|---|---|---:|---:|---:|---:|---:|---|
| 1 | Visibility of System Status | 3 | 3 | 3 | **4** | **+1** | Spinner + aria-busy ปิด 180ms debounce gap. Asset-list "กำลังโหลด…" intact `:331`. ไม่ใช่ 5 — ไม่มี role="status" live region สำหรับ save flow |
| 2 | Match System / Real World | 3 | 4 | 4 | 4 | — | At ceiling |
| 3 | User Control & Freedom | 2 | 3 | 4 | 4 | — | Dirty-form guard + Escape + free-text fallback intact |
| 4 | Consistency & Standards | 3 | 4 | 4 | **(5)** | +1* | Token regression fixed. Help-pop ใช้ design tokens. Dual-submit-by-name = W3C-canonical |
| 5 | Error Prevention | 1 | 4 | 4 | 4 | — | At ceiling |
| 6 | Recognition Rather Than Recall | 3 | 4 | 4 | 4 | — | Help-pop เพิ่ม recognition แต่ kbd hint อยู่ bottom-right แล้ว — marginal |
| 7 | Flexibility & Efficiency | 2 | 3 | 4 | **(5)** | +1* | "บันทึก + เปิดใบใหม่" + Ctrl+Enter + Home/End/PgUp/PgDn + tap-and-go free-text — full keyboard/mouse parity |
| 8 | Aesthetic & Minimalist | 3 | 4 | 4 | 4 | — | Help-pop เพิ่ม chrome 380px แต่ collapsed default — net neutral |
| 9 | Error Recovery | 1 | 3 | 4 | 4 | — | aria-describedby conditional fix; SR experience same |
| 10 | Help & Documentation | 1 | 3 | 3 | **4** | **+1** | F-IT-01 reference + 4 task-shaped bullets + kbd reference. ไม่ใช่ 5 — ไม่มี deep link / contextual help-per-field |
| **Total (4-cap)** | | **22** | **35** | **38** | **40** | **+2** | **Outstanding (ceiling reached)** |

*H4 และ H7 deserves 5 ถ้า rubric เปิด 5-cap — strict 4-cap คือ 40/40

## Anti-Patterns Verdict

**LLM round 4 audit** — 4 new pieces of chrome:

| Addition | AI-slop check | Verdict |
|---|---|---|
| `?` icon disclosure | Native `<details>` + Bootstrap icon + concrete F-IT-01 copy | **Earned** |
| Help-pop copy | 4 bullets bold-noun pattern (ChatGPT signature) แต่ tight + Thai + F-IT-01-grounded + ไม่มี intro paragraph | **Walks the line, lands fine** |
| Search spinner | Stock `.spinner-border` muted color right-edge | **Functional, not decorative** |
| Dual submit | Primary + outline-primary, distinct icons, title attr explains intent | **Earned** |

**Net**: ไม่มี AI-slop tells. Help-pop bullets ตาม bold-noun pattern แต่ copy workmanlike — ไม่ใช่ "elevate your workflow" register. "บันทึก + เปิดใบใหม่" copy เป็น genuinely operator-domain

**Deterministic scan**: 1 hit — Sarabun single-font (false positive Thai-first project)

## Fix Verification — 4/5 ✅ + 1 ⚠

| R3 Item | Status | Evidence |
|---|---|---|
| P2-NEW CSS token | ✅ | `:803-805` `var(--state-stalled-500)`, `var(--state-danger-500)`. No fallback hex |
| P3-NEW aria-describedby | ✅ | `:183` conditional-wrap whole attribute. Clean GET ไม่ render attr |
| H1 search spinner | ⚠ | DOM + setSearching wired ถูก แต่ spinner shows on empty-input focus (P3-NEW-R4 cosmetic) |
| H10 help affordance | ✅ | `:12-27` markup + `:858-900` styles + aria-label + F-IT-01 ref + kbd `<kbd>` |
| Cross save_and_new | ✅ | `:190-196` 2 submits + `web.py:1390` action param + dual redirect `:1467-1473` |

## Critical Assessment

### Heuristic 1 (Visibility): genuinely 4?

**WCAG 2.4.7 + 4.1.3 acceptance**:
- Spinner real Bootstrap `.spinner-border` position-absolute over input right edge `:62-64`, `:842-854` ✓
- `aria-busy="true"` on combobox `:58, :236` — NVDA + JAWS browse mode *announce* busy state on `role=combobox` (ARIA 1.1+) ✓
- `setSearching(true)` fires *before* 180ms timer `:303` — admin sees spinner the instant they type, no "did I press the key?" gap ✓

**Verdict**: Genuinely **4**, not artifact. To push 5 ต้อง `role="status"` live region for save flow

### Heuristic 10 (Help): genuine 4 or stub?

**Rubric expectation**: Findable. Task-shaped. Contextual. Doesn't pollute primary flow.

**Landed**:
- `<details>` native disclosure — keyboard (Space/Enter on summary), accessible, no JS dep ✓
- 4 bullets task-shaped (ผู้แจ้ง/ลักษณะปัญหา/ความเร่งด่วน/คีย์ลัด) reads like SOP not marketing ✓
- `<kbd>` keys styled ✓
- F-IT-01 reference grounds it in real document ✓
- `aria-label` meets 4.1.2 name/role/value ✓

**Missing for 5**:
- No **deep link** to full F-IT-01 PDF/HTML — "รายละเอียดเต็มอยู่ใน F-IT-01" is *reference*, not *link*
- No **contextual help per field** — `(?)` after each section legend would push higher
- No **keyboard discoverability** — admin must tab to icon (no `?` global shortcut)
- Popover doesn't trap focus

**Verdict**: Genuinely **4** (not stub). Above checkbox compliance — actually useful

## New Issues (Round 4)

### [P3-NEW-R4] Spinner flashes briefly on empty-input focus
- **Where**: `ticket_new.html:303` `setSearching(true)` unconditional before timer
- **Why**: focus into empty input → debouncedSearch('') → spinner shows for one tick → runSearch returns empty → clears. 80ms cosmetic flash
- **Fix**: `if (!q) { setSearching(false); closeDropdown(); return; }` at top of debouncedSearch

### [P3] `--accent-sky` fallback at app.css:796 (pre-existing R3 carry-over)
- `var(--accent-sky, #38bdf8)` — pre-R3 issue not flagged then. Same fallback-hex pattern. Fix: `var(--accent-sky)` only

### [Minor] Help-pop doesn't close on Esc
- `<details>` doesn't natively close on Escape. Easy fix at form level. Not score-affecting

### [Minor] Help-pop click-outside-to-close not wired
- Reporter dropdown has it `:391-395`; help-pop doesn't → consistency drift

### [Minor] `save_and_new` flash doesn't reset focus to typeahead
- Power-user expectation: focus jumps back to reporter input. 1 line: `inp.focus()` in DOMContentLoaded when query=บันทึก…ใหม่

**No P0. No P1. No P2.** All above P3 / minor

## Persona Update

**Alex** — Ctrl+Enter ✅, Home/End ✅, "save and create another" ✅. Remaining: focus restore + recent chips
**Sam** — Combobox ARIA ✅, aria-live ✅, aria-busy ✅, aria-describedby ✅. Remaining: role="status" live region for save flow
**Phone-call admin** — Dirty-form ✅, free-text reporter ✅, "save and create another" ✅. Remaining: recent-reporters chips

## Path Beyond 40/40 (5-cap or 50-pt rubric)

- H4 → 5 (already deserves with strict scoring)
- H6 → 5: surface "recent reporters" chip row (cross-cutting `/api/employees/recent` + MRU store)
- H7 → 5 (already deserves)
- H9 → 5: live `role="status"` for save-state instead of redirect-with-msg
- H10 → 5: deep link F-IT-01 + per-field contextual help

## Provocative Questions

1. **Help-pop เป็น band-aid สำหรับ IA ที่อ่านได้แล้ว?** ฟอร์มมี inline help บนทุก field + examples + asterisks. Popover repeats things form already says. คะแนน 4 *earned* หรือเพิ่ม `?` + ARIA + rubric *forces* 4? Score 5 อาจจะ **ลบ popover** + trust inline help

2. **save_and_new flash violates "no fly-by toast" principle.** Alert stacks visually กับ new form. Worth refactoring `base.html` flash เป็น `role="status"` aria-live auto-dismiss 4s?

3. **40/40 ที่ strict cap, last honest critique = design too clever?** Per-section accent colours + help-pop + dual submit + kbd hints + dirty-form guard + free-text fallback + spinner + save-and-new — dense page. Phone-call admin filing 30th ticket won't see most of it. R3→R4 jump = *visible chrome* not *substantive UX*?
