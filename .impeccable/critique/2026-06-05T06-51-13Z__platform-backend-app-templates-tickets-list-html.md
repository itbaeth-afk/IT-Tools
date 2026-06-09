---
target: platform/backend/app/templates/tickets_list.html
total_score: 20
p0_count: 1
p1_count: 2
timestamp: 2026-06-05T06-51-13Z
slug: platform-backend-app-templates-tickets-list-html
---
# Round 1 Critique — `tickets_list.html`

## Design Health Score

| # | Heuristic | Score | Key Issue |
|---|---|---|---|
| 1 | Visibility of System Status | 2 | No result count, no "filter X active" indicator, no spinner |
| 2 | Match System / Real World | 3 | Thai labels correct; "ค้นรหัส / เรื่อง / ผู้แจ้ง" placeholder hides that description is also searched |
| 3 | User Control & Freedom | 1 | No "ล้างตัวกรอง" while filters active; no saved views; no URL preset |
| 4 | Consistency & Standards | 3 | Reuses design tokens correctly; filter submit is icon-only against system voice |
| 5 | Error Prevention | 2 | Status dropdown mixes meta-grouping ("เปิดอยู่ ทั้งหมด") with individual statuses — easy mispick |
| 6 | Recognition Rather Than Recall | 2 | Active filters disappear into `<option>` state; no chip readout |
| 7 | Flexibility & Efficiency | 1 | No keyboard shortcuts, no bulk ops, no column sort, no saved views |
| 8 | Aesthetic & Minimalist | 3 | 9 equal-weight columns + 3 colored badges per row = badge competition |
| 9 | Error Recovery | 2 | Empty-state copy good; no search-query echo on 0 results |
| 10 | Help & Documentation | 1 | No `?` disclosure, no tooltips, no first-time hints |
| **Total** | | **20/40** | **Functional but Generic** |

## Anti-Patterns Verdict

**LLM**: Borderline AI-slop — genuine tokens underneath, generic IA. Filter row = canonical "5 dropdowns + search + button" admin-LTE pattern. 9 columns equal-weight = Google Sheets sprawl that PRODUCT.md explicitly anti-references. Only action = "สร้างใบงาน" (forgets 95% time admin spends on existing rows). No saved views, no chip-style active-filter readout, no result count.

**Compared to Linear/Notion**: Missing assignee avatars, priority icons (not text badges), inline status pills, hover row-actions, saved views, count-of-results.

**Deterministic scan**: 0 hits (clean — issues are IA/density, not pattern-level)

## What's Working

1. **Empty state thoughtful** — `:91-106` line-art SVG using `currentColor` to inherit hairline gray + recovery CTAs (clear filter / create new)
2. **Status/priority badges reuse design tokens correctly** — `:77,86` use `bg-prio-{{ priority }}` + `bg-status-{{ status }}` (tokens at app.css:164-171 with WCAG AA contrast notes). STATUS_LABELS lookup centralized
3. **Filter row uses `surface-hover` background** (app.css:206) — reads as recessed unit inside the filter card

## Priority Issues

### [P0] No row-level urgency signal — morning-triage <5s impossible
**Why**: 5-day-stalled urgent + 2-min-old normal render identical. PRODUCT.md principle #2 = "Anticipate, don't react", #5 = "Quiet by default". Router computes overdue (`web.py:1256-1261`) but template ignores `t.due_date` entirely. No overdue chip, no row-left stripe, no age-in-days.

**Fix**:
1. Left-border row stripe (border-left: 3px) for urgent+open red, stalled>2d amber, transparent otherwise — same vocabulary as KPI tiles + alert chips
2. "เปิดเมื่อ" relative time ("3 ชั่วโมง" / "5 วัน") with red text when >3d AND open; absolute date to `title=` attr
3. Overdue badge column merged into date cell: `.days-badge.expired` token already exists (app.css:408)

**Command**: `/impeccable harden tickets_list.html`

### [P1] No default useful view — admin lands on "all 50 tickets ever"
**Why**: `/tickets` with no params loads ALL statuses + created_at DESC. Admin closes 30/week → staring at done rows interspersed with open. Topbar "งานของฉัน" link uses `?assignee=ME&status=open` (proves team knows useful default) but bare URL doesn't. 200 visits/week × 2 dropdown clicks = 400 clicks of attention tax.

**Fix**: Default to `status=open` server-side when no params. Quick-filter chips above table: `[เปิดอยู่] [ของฉัน] [งานค้าง >3 วัน] [เกินกำหนด] [ทั้งหมด]`

**Command**: `/impeccable adapt tickets_list.html`

### [P1] Active filter state invisible — no chip readout, no "ล้างทั้งหมด"
**Why**: Filter to (stalled + urgent + somchai) → only indication = 3 dropdowns showing selected values. Admin walks away to fix printer, comes back, has to scan 5 selects to remember.

**Fix**: Chip readout row between filter-row and table: `[งานค้าง ×] [เร่งด่วน ×] [สมชาย ×] ล้างทั้งหมด · พบ 7 ใบงาน`. Each chip removes its own filter via link to current URL minus that param.

**Command**: `/impeccable clarify tickets_list.html`

### [P2] Submit button icon-only, against system voice
**Why**: `:48-51` `<button aria-label="กรอง"><i class="bi bi-funnel">`. Page-header CTA uses Thai verb ("สร้างใบงาน"); filter submit doesn't. PRODUCT.md voice rule: "ปุ่ม = กริยา + กรรม".

**Fix**: Either auto-submit on `<select>` change (Notion/Linear pattern, right move) OR widen to "กรอง" text + icon

**Command**: `/impeccable polish tickets_list.html`

### [P2] Branch + overdue filters supported server-side but absent from UI
**Why**: `web.py:1230` accepts `branch`, `:1233` accepts `overdue=1`. Neither in form. Dashboard "งานเกินกำหนด" KPI links to `?overdue=1` (or should) → admin lands with invisible filter active, no clear path back

**Fix**: Add "เกินกำหนด" toggle chip + `branch` select. OR remove unsurfaced params (fewer surfaces, fewer lies)

**Command**: `/impeccable extract tickets_list.html`

### [P3] Pagination shows "หน้า 1" without total count
**Why**: `_pagination.html:8-12` shows "แสดง 1-50" but no "of 247". `paginate()` deliberately avoids count() (works for grouped queries) but Ticket is flat — count trivial. Morning-triage needs "47 vs 247?" feel.

**Fix**: "พบ 247 ใบงาน · หน้า 1 / 5 · แสดง 1-50"

## Persona Red Flags

**Alex** (30/day): No keyboard shortcuts (/, j/k, n, 1-5). No bulk ops. No column sort (silent fail on header click). No row-hover actions.

**Sam** (a11y): Sticky `<thead>` fights with sticky topbar (untested but mechanical). No `<th scope="col">`. Row `<a>` to detail has no focus ring style. No `<caption>` or `aria-label` on table.

**Morning-triage IT admin**:
- See 3 most urgent in <5s? **NO** (P0)
- Overdue distinct? **NO** (server computes, template ignores)
- Filter persists? **PARTIAL** (URL yes, localStorage no, named views no)

## Minor Observations

1. `:75` inline `style="max-width: 280px"` magic number → `.col-title-truncate` class
2. Asset cell L80-82 fallback chain shows different identifiers in same column → tooltip + canonical
3. `:85` `{{ t.reporter_name or '—' }}` missing `.text-muted` wrapper (inconsistent with `:87` assignee)
4. No `<th scope="col">` on any header
5. Filter form is GET → correctly excluded from submit-guard, verified

## Provocative Questions

1. Admin opens 200×/day, morning answer = "open + urgent + overdue by SLA breach" — why is default sort `created_at DESC` + filter "ALL"?
2. 9 columns equal eye-weight but admin only needs 3 to decide "open this row?" — collapse to 3-column + row-subtitle? Linear/Notion/GitHub do this
3. Page feels like *search result*, not *register*. PRODUCT.md says register=product → admin's "office desk" not "queryable database"
