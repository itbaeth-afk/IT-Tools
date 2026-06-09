---
target: platform/backend/app/templates/assets_inbox.html
total_score: 23
p0_count: 2
p1_count: 1
timestamp: 2026-06-05T06-51-13Z
slug: platform-backend-app-templates-assets-inbox-html
---
# Round 1 Critique — `assets_inbox.html`

## Design Health Score

| # | Heuristic | Score | Key Issue |
|---|---|---|---|
| 1 | Visibility of System Status | 3 | Page badge `{{ rows\|length }}` good; no "X selected" live counter |
| 2 | Match System / Real World | 3 | Thai labels clean; "Stock" half-English; "collector" leaks in picker option |
| 3 | User Control & Freedom | 2 | No undo after Approve/Stock; Reject = 1-line confirm() |
| 4 | Consistency & Standards | 2 | Empty state diverges from `.empty-state` token (used in `assets_list.html`) |
| 5 | Error Prevention | 2 | Approve+bulk_employee_id silently overwrites collector-suggested user (NO warning) |
| 6 | Recognition Rather Than Recall | 2 | Picker↔Approve relationship buried in label; no visual link |
| 7 | Flexibility & Efficiency | 2 | No shortcuts, no shift-click range, no quick-filter |
| 8 | Aesthetic & Minimalist | 3 | Clean; could drop "วันที่ส่ง" on narrow |
| 9 | Error Recovery | 2 | Flash "อนุมัติ 5 เครื่อง" doesn't say which 5; silent-skip-on-race invisible |
| 10 | Help & Documentation | 2 | Picker label references button name "อนุมัติ + ผูกกับคนนี้" that DOESN'T EXIST |
| **Total** | | **23/40** | **Functional / needs polish** |

## Anti-Patterns Verdict

**LLM**: Low-slop but conventionally so. Textbook bulk-action bar (Gmail/Linear/Jira do this). No stock-image empty state, no marketing copy, no decorative gradients. Honest 113-line scope.

**Tells that pull slop signal up**:
- 3 buttons same visual tier despite wildly different reversibility (Approve+Stock should be twins, Reject estranged)
- Picker placed LEFT of buttons → suggests it affects all 3, but actually only affects Approve (silent "dead UI" for Stock + Reject)
- Empty state doesn't use `.empty-state` token (inconsistency with `assets_list.html:142-158`)

**Net: 6/10 slop-resistance** — junior-on-autopilot, not Claude-on-autopilot

**Deterministic scan**: 0 hits

## What's Working

1. **Honest scope** — 113 lines, one form, three buttons, one table. No accordion-of-doom. Matches PRODUCT.md anti-Sheets ethos
2. **Server-side action enum sound** — `name="action" value="..."` on same form serves 3 ops via one POST handler. Right HTML pattern
3. **Inline employee warning chip** — `e.asset_count` annotation `⚠ มี {{ asset_count }} เครื่อง` in picker option. Genuine product thinking: assigning 4th laptop to someone with 3 sees smell BEFORE clicking Approve

## Priority Issues

### [P0] Help text references button that doesn't exist
**Where**: Picker label = `ผู้ใช้ที่จะผูก (ถ้าเลือก 'อนุมัติ + ผูกกับคนนี้')` → actual button = `อนุมัติที่เลือก`

**Why**: Stale spec leak (button renamed mid-design). Admin scans for quoted name, doesn't find it, decides picker broken/unused. Breaks Nielsen #10 + undermines trust in EVERY label on page.

**Fix**: Either rename button to match label OR drop parenthetical entirely; make picker-button relationship VISUAL (compound control)

**Command**: `/impeccable harden assets_inbox.html`

### [P0] "Approve" is 2 operations in 1 button
**Where**: `bulk_employee_id` empty → Approve = keep collector's guess. Set → Approve = overwrite ALL selected rows. Same button, different outcome.

**Why**: BIGGEST FOOTGUN on the page. Admin selects 20 rows, picks employee for row 1, scrolls down ticking checkboxes, never realizes pick applies to all 20. Server (`web.py:1747`) silently does `a.employee_id = bulk_eid` for every row. No diff, no confirm, no "this will overwrite 14 existing assignments".

**Fix**: 2 visible buttons:
- `อนุมัติ (ใช้ผู้ใช้ที่ collector แจ้ง)` (picker empty)
- `อนุมัติ + ผูกกับ [picker]` (only enabled when picker set)

Or: compound visual `อนุมัติที่เลือก [▼ ใช้ผู้ใช้ที่ collector แจ้ง]` — picker becomes dropdown attached to button, relationship structural not textual

**Command**: `/impeccable harden assets_inbox.html`

### [P1] Action bar not sticky during 30+ row review
**Where**: Card holding picker + 3 buttons scrolls offscreen as admin reviews row 25 of 30.

**Why**: Burst use case (branch onboarding = 30 PCs). Page designed for batch processing but batch UI evaporates the moment batching starts.

**Fix**: `position: sticky; top: 0; z-index: 10;` on action card. Or float slim bottom bar (Linear-style) with "N selected · [Approve] [Stock] [Reject]" + live count via JS

**Command**: `/impeccable adapt assets_inbox.html`

### [P2] Empty state regresses from codebase pattern
**Where**: Uses `text-center text-muted py-5` block instead of `.empty-state` / `.empty-title` / `.empty-hint` tokens (used in `assets_list.html:141-159`)

**Why**: Visual inconsistency across 2 pages admin sees back-to-back. Also misses teaching opportunity: new admin who's never had PENDING asset doesn't know HOW they appear. Current copy says "collector ส่งมาใหม่จะปรากฏที่นี่" but doesn't link to setup docs

**Fix**: Use `.empty-state` token + SVG + secondary line linking `/settings?tab=agent`

**Command**: `/impeccable onboard assets_inbox.html`

### [P2] `confirm()` inadequate for destructive button
**Where**: `onclick="return confirm('ลบอุปกรณ์ที่เลือกออกถาวร?')"` — browser-default modal, no count of deleted, no list, no type-DELETE friction

**Why**: Reject hard-deletes (`web.py:1741 db.delete(a)`). No soft-delete, no recovery, no audit (log_asset_changes runs only on other branches). Misclick = permanent data loss

**Fix**: Real Bootstrap modal: "ลบ N อุปกรณ์? · <ul of pc_names> · พิมพ์ DELETE เพื่อยืนยัน". OR minimum: interpolate count via JS. BONUS: soft-delete (REJECTED status) for 7 days

**Command**: `/impeccable harden assets_inbox.html`

### [P3] "Stock" button next to picker but ignores it
**Where**: `value="stock"` ignores `bulk_employee_id` entirely (`web.py:1750 employee_id=None`). Lives in same flexbox row immediately right of picker.

**Why**: Spatial grouping implies functional relationship — admin who just picked employee + clicks Stock has every reason to think picker matters. It doesn't.

**Fix**: Spatial separation — picker + Approve in one cluster, vertical hairline `<div class="vr">`, Stock, wider gap, Reject (destructive segregated). 3 semantic groups: assign / shelve / discard

## Persona Red Flags

**Alex** (20 PENDING after lunch):
- No shift-click range selection (20 boxes manually)
- No Cmd/Ctrl+Enter submit shortcut
- No "selected: N" running count
- Action bar scrolls away during review
- Post-submit re-render from top → loses scroll position

**Sam** (a11y):
- `#select-all` checkbox no `aria-label` (SR hears "checkbox, unchecked" no name)
- Same for `.row-check` rows
- No `aria-live` for selection count
- Native `confirm()` lacks structured content
- Reject button color-only distinguished from Stock (deuteranopia 5% of males)

**IT admin reviewing 30 PCs from new branch onboarding**:
- Picker option label = `name + email + asset_count` — no dept/branch visible → picking "Songkhla branch manager" requires knowing name
- No filter PENDING by branch/department (assets_list has it; this page doesn't)
- No bulk-set-asset-type (collector laptop→PC misguess)
- No "Approve all" master button (must select-all + approve = 2 clicks)
- One POST: race-row silently skipped (`web.py:1739 continue`), no indication

## Minor Observations

1. Date format `%d/%m/%Y %H:%M` vs `assets_list.html` uses `%Y-%m-%d` — 2 formats same data
2. `device_code or pc_name or '—'` first column — admin should know which it is (different mental models)
3. No serial duplicate detection (collector ran twice → 2 PENDING rows same S/N)
4. Select-all toggle doesn't use Bootstrap `checkbox.indeterminate` for partial-selection
5. Page header badge uses `text-bg-warning` (amber) — per DESIGN.md, amber = "งานค้าง" (stuck/overdue). PENDING isn't stuck, it's awaiting decision. Use neutral or info-blue

## Provocative Questions

1. Why is "อนุมัติ" the default-styled green button when "เก็บเป็น Stock" is the safer action? Stock is lossless — can always assign later
2. Should this page exist or be a filter chip on `/assets`? Data model is just `status=PENDING`. Main list with PENDING filter + bulk-action bar = one mental model instead of two
3. What's the actual cost of getting Approve wrong? If fully reversible → make 1-click zero ceremony. If not → needs more friction
