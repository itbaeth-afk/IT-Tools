---
target: platform/backend/app/templates/dashboard.html
total_score: 24
p0_count: 0
p1_count: 2
timestamp: 2026-06-05T06-51-13Z
slug: platform-backend-app-templates-dashboard-html
---
# Round 1 Critique — `dashboard.html`

## Design Health Score

| # | Heuristic | Score | Key Issue |
|---|---|---|---|
| 1 | Visibility of System Status | 3 | KPI delta caption confuses; no "last updated" timestamp |
| 2 | Match System / Real World | 4 | Thai-first domain-correct; no jargon leakage |
| 3 | User Control & Freedom | 3 | Carousel pause sticky (good); KPI affordances inconsistent (tile 1/4 not links, 2/3 are) |
| 4 | Consistency & Standards | 2 | KPI tile linkability inconsistent; 3px vs 4px stripe; h1 ≈ h2 ≈ card-title sizing |
| 5 | Error Prevention | 3 | First-run confirm, bell 99+ clamp, workload_max=1 guard |
| 6 | Recognition Rather Than Recall | 3 | Carousel BURIES 3 of 4 charts behind 8s rotation (recall-by-time = antithesis of recognition) |
| 7 | Flexibility & Efficiency | 2 | No keyboard nav for slides, no expand-all, no reorder/pin |
| 8 | Aesthetic & Minimalist | 2 | 9 vertical blocks, 3 vocabularies above fold, motion density violates "Quiet by default" |
| 9 | Error Recovery | n/a | Read-only page; only mutation has confirm |
| 10 | Help & Documentation | 2 | No tooltips, no help icon, no docs link, no ? overlay |
| **Total** | | **24/40** | **Acceptable** |

## Anti-Patterns Verdict

**LLM**: **Pass with one orange flag**. Not the gradient-hero-metric SaaS template. KPI tiles flat-white with 4px state-colored border-left (justified by DESIGN.md as encoded data). No gradient text, no tracked uppercase eyebrows, no 01/02/03 markers, no identical-card grid. Empty states teach instead of just "No data". Color discipline = state band reserved for state.

**Orange flags**:
1. **Workload bar fill = `linear-gradient(90deg, info-500 → accent-sky)`** — gradients on data bars are decorative. Solid `--state-info-500` correct
2. **Topbar avatar = `linear-gradient(135deg, info-500, accent-sky)`** — pure decoration in puritan system

**Deterministic scan**: 0 hits (LLM caught the gradient slips, not the detector)

## What's Working

1. **State-color reservation discipline real** — every saturated hue is coded signal (KPI border-stripe, days-badge fill, ticket-status badge, priority chip). Asset-type palette on different element (badge not status column) so type+status can never collide. Hardest discipline to keep in a dashboard, lived not just documented
2. **Days-badge pill in expiring list** (`expired/soon/warn/ok`) — 88px fixed-width grid + asset name + employee+dept + date. Eye lands on "เหลือ 17 วัน" first = exactly what admin needs to triage. "Anticipate, don't react" rendered correctly
3. **First-run banner gradient (sky-tint → white)** = correct register signal "transient guidance". Auto-dismiss when complete + manual "ไม่ต้องแสดงอีก" confirm respects operator. Dashed border-bottom differentiates list rhythm from table

## Priority Issues

### [P1] Carousel hides 3 of 4 charts behind timer
**Where**: 4-slide carousel with `data-bs-interval="8000"`. Admin waits up to 24s for slide 4 (expiring list = MOST actionable).

**Why**: PRODUCT.md says dashboard exists so "admin sees Antivirus หมดอายุใน 30 วัน ก่อนผู้ใช้แจ้ง". Slide 4 = highest-value, hidden behind rotation. Source of worst persona red flags (Alex glancer waits, Sam a11y deals with auto-rotate, contradicts "Quiet by default"). Admin leaves page open all day — they have all the vertical space they want.

**Fix**: Replace 4-slide carousel with 2x2 grid on xl, stacked on lg-and-below. Promote slide 4 (expiring) to largest cell OR pull out as dedicated "ใกล้หมดอายุ" card. Donut + bar are lowest-value (asset types change once/quarter). If carousel must stay → default PAUSED, opt-in rotation

**Command**: `/impeccable distill dashboard.html`

### [P1] Alert strip louder than data deserves
**Where**: "งานเร่งด่วน 3" (`bi-lightning-charge-fill` + danger border) sits next to "ไม่ sync >60 วัน" (`bi-broadcast-pin` + warn border) — info-level housekeeping gets same chip prominence.

**Why**: PRODUCT.md: "alert/badge ต้องสงวนไว้สำหรับสถานการณ์ที่ต้องการ action จริง." 5 chip styles using same border-left vocabulary = "five emergencies" — dilutes actual ones. `bi-lightning-charge-fill` for "งานเร่งด่วน" = wrong register (battery/power icon)

**Fix**: Split into 2 tiers:
- **action-required** (urgent + overdue + AV expired) → danger/warn chips
- **FYI** (AV warn 30d, stale sync) → one-line muted note (not chip)

Drop chip icons (color stripe + text already carries semantic). Keep one icon only on danger tier

**Command**: `/impeccable quieter dashboard.html` (alert strip specifically)

### [P2] KPI tile semantics inconsistent + affordances mismatch
**Where**:
- Tile 1 "ใบงานเปิดอยู่" — NOT a link
- Tiles 2-3 "งานค้าง / กำลังทำ" — links to filtered ticket lists
- Tile 4 "เสร็จแล้ว" — NOT a link
- Hover lift fires on ALL 4 (admin learns "lifts = clickable", tile 1+4 are dead)
- Tile 4 shows `{{ resolved_today }} / {{ resolved_this_week }}` (compound number, 2 time windows = working-memory tax)
- Tile 4 delta caption = "อุปกรณ์รวม X เครื่อง" (orphaned stat smuggled into wrong tile — nothing to do with resolved)

**Fix**:
1. Make all 4 tiles clickable to filtered views
2. Drop `/ resolved_this_week` from big number; put in delta caption "วันนี้ 3 · สัปดาห์นี้ 14"
3. Move "อุปกรณ์รวม X เครื่อง" out of KPI row entirely (belongs in asset section or sidebar footer)
4. Remove hover lift from non-clickable, OR commit by making clickable

**Command**: `/impeccable clarify` then `/impeccable polish`

### [P2] Visual hierarchy flat — page reads as content sheet not triage board
**Where**: h1 (1.45rem) ≈ chart slide h2 (1.15rem) ≈ card-title h2 (1.15rem). All same x-position, Sarabun 600, with leading bi-icon. KPI value (1.7rem) is largest text — count outranks page identity.

**Why**: From across screen, page reads as 6+ similar-weight cards. "I'm on Dashboard" identity moment weaker than should be; eye has no priority path. Linear/Notion home = one big number/headline, everything else recessive.

**Fix**:
1. **Demote page-header h1** — "Dashboard" + speedometer redundant with sidebar active state. Replace with date+greeting line or workstation header ("วันพฤหัสบดี 5 มิ.ย. 2026 — งานเปิด 14 ใบ")
2. **Promote KPI state through more than 4px stripe** — when "งานค้าง" non-zero, tile gets soft warm tint (`color-mix(in oklab, var(--state-stalled-500) 4%, var(--surface))`). 4px stripe only works close-range
3. **Add density variation** — KPI row + alert strip + recent-tickets all on white-tinted-cool surface same elevation. Drop cards-around-everything reflex; let recent-tickets breathe on page background with hairlines

**Command**: `/impeccable layout dashboard.html`

### [P3] First-run checklist has 6-month problem
**Where**: Banner shows when items incomplete + admin hasn't dismissed. Auto-hides when 6 complete. BUT dismiss = **system-wide setting** ("once any admin says 'I'm done with setup', subsequent admins don't see it either"). Combined with confirm copy "ซ่อนเช็คลิสต์นี้ถาวร" — fresh admin joins month 6, hasn't enabled own 2FA → never sees checklist again. **2FA item is per-user state; banner is system-wide.** Bug masquerading as feature.

**Fix**: Split items into:
- **per-user**: password change, 2FA setup
- **system**: SMTP, Telegram, employees, topics

Dismiss only hides system items. Per-user items → user-menu dropdown as "เสร็จสิ้นการตั้งค่าบัญชีของคุณ" disclosure

**Command**: `/impeccable harden _first_run.html`

## Cognitive Load (4/8 FAIL)

| # | Check | Pass/Fail |
|---|---|---|
| 1 | Single focus | **FAIL** First-run + alert + KPI all compete above fold |
| 2 | Chunking ≤4/group | PASS (KPI=4, chips capped) |
| 3 | Grouping | PASS (hairlines + cards separate) |
| 4 | Visual hierarchy | **FAIL** h1≈h2≈card-title all 1.15-1.45rem |
| 5 | One thing at a time | **FAIL** Carousel auto-rotates 8s pulls attention mid-decision |
| 6 | Minimal choices ≤4 | PASS |
| 7 | Working memory | **FAIL** Chip count (47) and slide-4 list (proof) hidden behind timer — can't see together |
| 8 | Progressive disclosure | PASS-ish (first-run good, carousel bad) |

**4/8 fail = high cognitive load. Critical fix needed.** Carousel does most damage; flat hierarchy does rest

## Persona Red Flags

**Alex** (glances 20×/day):
- Carousel forces wait or click for slides 2-4 — learns to pause-on-slide-4
- KPI tile 1 not clickable (hover lift fires anyway, learns "lifts=clickable", wastes 2s)
- No keyboard shortcut "go to my tickets"
- Workload bars don't link to staffer's filtered queue

**IT admin 8am-glance** (project-specific):
- Above-fold competes: first-run + alert + KPIs + carousel start
- Most actionable list (slide 4) slowest to reach — friction at exactly wrong place
- "เสร็จแล้ว วันนี้/สัปดาห์นี้" pairing 2 windows in 1 tile = useful end-of-day, less at 8am

**Sam** (a11y):
- Auto-rotating carousel = WCAG 2.2.2 problem
- Pause button visual-only, no `aria-pressed`, per-session not per-user
- KPI 4px stripe near-invisible for low-vision
- Icon at 0.55 opacity = state by color alone

## Minor Observations

1. Slide 1 legend uses `&nbsp;` for spacing (2009 move) + mixes legend with help text
2. `text-truncate style="max-width:240px"` on recent-tickets title = inline magic number → CSS class
3. `<i class="bi bi-* text-primary">` uses Bootstrap primary (`#0d6efd`) not `--state-info-500` (`#3b82f6`) — token bypass
4. `.bar-fill` gradient fill = AI-slop tell. Solid `--state-info-500` correct
5. Workload empty state ("ยังไม่มีเจ้าหน้าที่") doesn't use `.empty-state` token (app.css:1021)

## Provocative Questions

1. **Does dashboard need carousel at all?** Trend useful for "keeping up?" — donut + bar = quarterly questions. Slide 4 (expiring) = only daily-actionable chart. Move others to `/assets`?
2. **What if page-header = one-line situation summary?** ("วันพฤหัสบดี 8:42 น. · งานเปิด 14 · เร่งด่วน 3 · ใกล้หมดอายุ 8") + chips become drill-down links — first sentence IS the triage
3. **What if workload was primary content not sidebar widget?** PRODUCT.md: admin job = "รับ ticket จ่ายงาน". Full-width workload row per-staffer (open + urgent + last activity) = "who has bandwidth right now" answer in 10s

---

**Single highest-leverage move**: killing/shrinking the carousel — one fix improves cognitive load items 5+7, heuristics 6+7+8, primary 8am persona simultaneously
