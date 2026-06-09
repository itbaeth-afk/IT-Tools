---
target: platform/backend/app/templates/ticket_new.html
total_score: 22
p0_count: 1
p1_count: 3
timestamp: 2026-06-02T04-41-43Z
slug: platform-backend-app-templates-ticket-new-html
---
# Design Critique — `ticket_new.html`

## Design Health Score

| # | Heuristic | Score | Key Issue |
|---|-----------|-------|-----------|
| 1 | Visibility of System Status | 3 | Submit-guard spinner is good; typeahead has no "Searching…" affordance during 180ms debounce. |
| 2 | Match System / Real World | 3 | Field order matches F-IT-01 paper form; "ปกติ" priority with a "ด่วน ภายในวันที่" date column on the same row is contradictory by paper-form transcription. |
| 3 | User Control and Freedom | 2 | Clearing the reporter input doesn't reset the hidden `reporter-id` — admin picking the wrong employee has to retype-and-clear by hand. No "clear all" or undo. |
| 4 | Consistency and Standards | 3 | Card / page-header / btn-primary all on system. Breaks: inline `style="max-width:880px"` and `style="display:none"` instead of utility classes. |
| 5 | Error Prevention | 1 | No `required`, no `maxlength`, no `min` on `due_date` (past dates allowed). Server accepts empty `description` + empty `reporter_name` → phantom tickets. The single biggest gap. |
| 6 | Recognition Rather Than Recall | 3 | Typeahead surfaces by name/email/phone (excellent). Category radios offer no inline examples — "Internet/Network" vs "Hardware" is ambiguous for "Wi-Fi adapter on a notebook". |
| 7 | Flexibility and Efficiency | 2 | No keyboard nav on the typeahead dropdown (click only). No Ctrl+Enter to submit. No "Save and create another" for bursty intake (5 phone calls back-to-back). |
| 8 | Aesthetic and Minimalist Design | 3 | "วันที่แจ้ง" readonly eats 3/12 columns for a field nobody looks at; "ด่วน ภายในวันที่" is always visible despite being meaningful only when priority=high. |
| 9 | Error Recovery | 1 | If POST 500s/422s, all typed data is lost — no server-side re-render-with-values path. The submit-guard locks the button; nothing un-locks on failure. |
| 10 | Help and Documentation | 1 | Zero. No help icon, no F-IT-01 legend, no tooltip on "ความจำเป็น" explaining SLA implications. First-day admin has nothing. |
| **Total** | | **22/40** | **Acceptable** |

## Anti-Patterns Verdict

**LLM assessment**: Mild AI-shaped, with a strong product-register save by the underlying tokens. An IT admin fluent in Notion/Linear wouldn't say "AI made this" at a glance, but would pause at:
- The form is one undifferentiated `.row g-3` stack — 8 semantic sections (reporter / dept-branch-date / asset / category / priority / due-date / description / actions) flow together with no `<fieldset>`, no sub-heading, no visual break. The "convert this paper form to HTML" reflex.
- `bi-plus-lg` is a generic `+` icon next to "สร้างใบแจ้งปัญหา IT" — Notion/Linear use a contextual ticket/clipboard icon.
- Hard-coded inline `style="max-width:880px"` — magic number, no token.
- Placeholder-as-instructions: `"พิมพ์ชื่อ / อีเมล / เบอร์โทร เพื่อค้นหา…"` and the description's `"บรรทัดแรกจะใช้เป็นชื่อใบงาน"` should be `<small class="form-text">`. Placeholders disappear the moment the admin starts typing.
- `hardware` hard-coded as default checked with no rationale.

**Absence of tells (the saves)**: No emoji in headings. No gradient. Buttons are Thai verb+object ("บันทึกข้อมูล"). Date uses `dd/mm/yyyy`. Typeahead with autofill of dept/branch/asset list is a *real* product feature, not slop framing — that alone keeps it from being unsalvageable.

**Deterministic scan** (`detect.mjs` on the file + app.css + base.html):
- `app.css:751` — `transition: width 400ms` on `.first-run-progress` bar fill. Real catch (P3): animating layout properties causes jank. Use `transform: scaleX()` instead.
- `base.html:14` — "Single font for everything (Sarabun)". **False positive** for this project. PRODUCT.md + product register both prescribe one well-tuned family for product UIs; Sarabun is the Thai-first choice. Drop.

**Visual overlays**: Browser injection unavailable in this Claude Code environment — skipped. CLI detector + source review only.

## Overall Impression

The data layer is genuinely good — the typeahead → autofill chain (employee → dept + branch + assets) is the one place this form *beats* the paper original, and it earns its complexity. The form layer is bare bones: 8 fields shoved into one card with no validation, no chunking, no keyboard accelerators, no recovery path. Admins on day-3 will trust the data layer because it autofills, but pause at the leaky validation that lets phantom tickets through. The single biggest unlock is **P0 validation + server re-render** before anything else — without it, every other polish sits on top of a leaky bucket.

## What's Working

- **Employee typeahead + autofill chain** (`ticket_new.html:14-25`, `:179-222`): typing 2-3 chars returns matched employees by name/email/phone; picking one autofills dept, branch, and loads the employee's assets. Earns its complexity.
- **Conditional asset-note input** (`:56-59`, `:224-235`): only appears when admin chooses "อื่น ๆ (ระบุเอง)" from the asset dropdown — clean progressive disclosure for off-roster equipment.
- **Submit guard from `base.html:85-119`**: spins the button + freezes on submit, resets on bfcache. Prevents the double-ticket race that every paper-to-web port hits.

## Priority Issues

### [P0] No client-side or HTML-level validation on required fields
- **Why it matters**: The route accepts empty `description`, empty `reporter_name`, and `asset_id_int=None`. An admin who tabs through and hits "บันทึกข้อมูล" by accident creates a phantom ticket titled "อื่น ๆ" with no body. The submit-guard's `if (!form.checkValidity()) return` (`base.html:112`) is a no-op because nothing in the form has `required`. At 20-50 tickets/day, this *will* happen and pollutes the table.
- **Fix**: Add `required` to `#reporter-search` (with `setCustomValidity` cleared once a typeahead pick is made), `required` to `#t-desc`, `minlength="10"` on description. Re-render the form with submitted values on validation failure server-side. Set `min="{{ now.strftime('%Y-%m-%d') }}"` on `#t-due`.
- **Suggested command**: `/impeccable harden`

### [P1] No keyboard navigation on the typeahead dropdown
- **Why it matters**: An admin filing 30 tickets/day for the same 5 people uses keyboard reflexively. Currently they must mouse-click each pick (`:179-222` — only `click` is wired, no `keydown`). The single biggest throughput regression vs AppSheet, which auto-picked on Enter. Persona Alex abandons here.
- **Fix**: Wire `keydown` on `#reporter-search`: ArrowDown highlights next `[data-id]`, Enter triggers the same flow as click, Escape closes. Add `aria-activedescendant` for screen reader users. Also bind Ctrl+Enter on the form to submit.
- **Suggested command**: `/impeccable adapt`

### [P1] Form has no visual chunking — 8 sections read as 1 wall
- **Why it matters**: Eyes have nowhere to rest. Admin can't scan "did I do the reporter part?" → "did I do the issue part?" because there's no boundary. On second-day use, forces re-reading every label. Fails cognitive-load chunking + visual hierarchy checks.
- **Fix**: Split into 3 labeled `<fieldset>` blocks with a small `<legend>` each: **ผู้แจ้ง** (reporter + dept + branch + date), **ปัญหา** (asset + category + description), **ความเร่งด่วน** (priority + due-date). Use a hairline divider, not nested cards (nested cards are an absolute ban).
- **Suggested command**: `/impeccable layout`

### [P1] "ด่วน ภายในวันที่" always visible, decoupled from priority
- **Why it matters**: When `priority=ปกติ`, `due_date` is meaningless — there's no SLA tied to "normal + due Friday". But the field sits there, accepts input, and the admin wonders whether to fill it. The date picker also accepts past dates (no `min`), so "ด่วน ภายใน 2025-01-01" is silently allowed.
- **Fix**: Hide the due-date column unless `priority=high` is selected (toggle via `change` listener on the radio). Relabel from "ด่วน ภายในวันที่" to "ต้องเสร็จภายใน" — current label is an ambiguous fragment.
- **Suggested command**: `/impeccable clarify`

### [P2] No help or examples on the category radios
- **Why it matters**: "Internet หรือ Network down" vs "คอมพิวเตอร์และอุปกรณ์ต่อพ่วง (Hardware)" is ambiguous for "Wi-Fi adapter on a notebook stopped working". Admin pauses, decides, moves on — but consistency across the team suffers: one admin picks `network`, another picks `hardware`, downstream reporting is messy.
- **Fix**: Add one-line `<small class="text-muted d-block">` example under each radio: *"เช่น Wi-Fi office, สายแลน, switch"* under network; *"เช่น เครื่องไม่บูต, จอเสีย, mouse/keyboard ใช้ไม่ได้"* under hardware. Inline, not tooltip.
- **Suggested command**: `/impeccable document`

## Persona Red Flags

**Alex (Power User — IT admin filing 30 tickets/day)**:
- No keyboard nav in the typeahead — mouse-click every pick. ~3s × 30 = 90s/day of pure friction.
- No "Save and create another" — bursty intake (5 calls in 10 min) means 5× full page-loads.
- No Ctrl+Enter submit — primary CTA is mouse-only.
- `cat-hardware` `checked` default doesn't remember if Alex just filed three `software` tickets in a row.

**Sam (Accessibility-dependent)**:
- `<div class="dropdown-menu">` at line 22 has no `role="listbox"`, no `aria-expanded`, no `aria-activedescendant` — screen reader user types "นาย ก" and hears nothing about results appearing.
- `aNote.focus()` at line 229 moves focus into the suddenly-appearing input without announcing the new field — Sam doesn't know why focus jumped.
- No `aria-required` anywhere (compounds with P0).
- The hidden `reporter-name` accepts free-text whatever was typed last with no confirmation — Sam can't tell if "this is what will be submitted".

**Jordan (First-Timer — new hire, day 2)**:
- No legend, no help, no `?` icon — four category radios with one pre-checked, no idea whether to leave it or change it.
- Types "Mr. K" with no employee match, dropdown shows "ไม่พบพนักงาน", Jordan doesn't know if the submit will succeed or fail. (Spoiler: succeeds silently with `reporter_name="Mr. K"` and no employee link → ghost ticket.)
- "ด่วน ภายในวันที่" with no asterisk, no min-date, no inline explanation of SLA terms.

**Project-specific persona: "IT แอดมินกรอก ticket แทนพนักงานที่เพิ่งโทรมา"**
*Phone in one hand, headset on, employee saying "Wi-Fi ใช้ไม่ได้ค่ะ ขอด่วนนะคะ" — admin needs to capture <60s while caller is still on the line.*
- Typeahead requires admin to know spelling — caller "วรรณวิภา" vs admin types "วันวิภา" → no fuzzy match, no "did you mean", abandons search → free-text ghost ticket.
- `hardware` pre-checked; caller says "Wi-Fi" → admin's reflex is network → must consciously override.
- Description textarea is at the *bottom* — by the time admin scrolls there they've forgotten the third symptom. Should be near top for live-call entry, or sticky scratchpad for verbatim transcript.
- No "phoned in" flag — no way to record "this ticket came from phone call to Wong, not the bot".
- No draft persistence in `localStorage` — admin Ctrl-clicks sidebar to look up an asset tag, loses everything on return.

## Minor Observations

1. **`:10` inline `style="max-width:880px"`** — magic number. Move to `.form-narrow` utility (`max-width: 55rem`).
2. **`:70` hard-coded `cat-hardware` default checked** has no rationale visible. Either move to a Python constant (`TicketCategory.DEFAULT`) or remove `checked` and force the admin to pick (helps the consistency/reporting issue under P2).
3. **`:44` readonly date field** could be `<input type="hidden">` + a `<small>` showing today — readonly field looks editable, can't be, eats a column.
4. **`:105` placeholder carries the behavior contract** ("บรรทัดแรกจะใช้เป็นชื่อใบงาน") — that's not placeholder copy, that's a permanent caption. Promote to `<small class="form-text text-muted">` below the textarea.
5. **`:144` typeahead empty state** "ไม่พบพนักงาน" has no CTA. A "บันทึกเป็นชื่ออิสระ" affordance would close the ambiguity loop for Jordan and the phone-call persona.
6. **`app.css:751` `transition: width`** on `.first-run-progress` — animate `transform: scaleX()` instead to avoid layout jank.

## Questions to Consider

- **What if the form were two screens, not one?** Screen 1: reporter (typeahead takes the whole card) → Continue. Screen 2: issue details with reporter shown as a chip up top. Admin never loses context, each screen has one focus. Paper F-IT-01 prints identically. Throughput vs extra-navigation tradeoff?
- **What if "บันทึกข้อมูล" had a secondary "บันทึกและเปิดใบใหม่"?** A power user filing 5 tickets in a row saves 5× page loads. Is print-each-ticket actually compatible with bursty entry, or is print-at-end-of-day the real flow?
- **What if the typeahead remembered the last 3 employees this admin filed tickets for as quick chips above the search?** For the phone-call persona, 80% of calls within a single shift are repeat callers. Three chips would beat any search.
