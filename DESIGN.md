---
name: IT-Tools
description: Internal IT asset + repair-ticket dashboard for IT operators
colors:
  ink: "#0f172a"
  body-text: "#1f2937"
  muted: "#64748b"
  hairline: "#e2e8f0"
  content-bg: "#f5f7fb"
  surface: "#ffffff"
  surface-hover: "#f8fafc"
  slate-sidebar: "#1e293b"
  slate-sidebar-deep: "#0f172a"
  sidebar-fg: "#cbd5e1"
  accent-sky: "#38bdf8"
  state-info: "#3b82f6"
  state-stalled: "#f59e0b"
  state-working: "#3b82f6"
  state-done: "#10b981"
  state-danger: "#ef4444"
  state-warn-soft: "#fef3c7"
  state-danger-soft: "#fee2e2"
  state-done-soft: "#d1fae5"
typography:
  display:
    fontFamily: "Sarabun, system-ui, -apple-system, 'Segoe UI', Tahoma, sans-serif"
    fontSize: "1.45rem"
    fontWeight: 600
    lineHeight: 1.3
    letterSpacing: "normal"
  title:
    fontFamily: "Sarabun, system-ui, -apple-system, 'Segoe UI', Tahoma, sans-serif"
    fontSize: "1.15rem"
    fontWeight: 600
    lineHeight: 1.35
    letterSpacing: "normal"
  body:
    fontFamily: "Sarabun, system-ui, -apple-system, 'Segoe UI', Tahoma, sans-serif"
    fontSize: "0.95rem"
    fontWeight: 400
    lineHeight: 1.55
    letterSpacing: "normal"
  label:
    fontFamily: "Sarabun, system-ui, -apple-system, 'Segoe UI', Tahoma, sans-serif"
    fontSize: "0.82rem"
    fontWeight: 600
    lineHeight: 1.4
    letterSpacing: "0.04em"
  metric:
    fontFamily: "Sarabun, system-ui, -apple-system, 'Segoe UI', Tahoma, sans-serif"
    fontSize: "1.7rem"
    fontWeight: 700
    lineHeight: 1.1
    letterSpacing: "normal"
rounded:
  sm: "4px"
  md: "8px"
  lg: "12px"
  xl: "14px"
  pill: "20px"
  full: "9999px"
spacing:
  xs: "4px"
  sm: "8px"
  md: "14px"
  lg: "18px"
  xl: "28px"
components:
  button-primary:
    backgroundColor: "{colors.state-info}"
    textColor: "{colors.surface}"
    rounded: "{rounded.sm}"
    padding: "8px 14px"
    typography: "{typography.body}"
  button-outline:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.muted}"
    rounded: "{rounded.sm}"
    padding: "8px 14px"
    typography: "{typography.body}"
  badge-stalled:
    backgroundColor: "{colors.state-stalled}"
    textColor: "{colors.surface}"
    rounded: "{rounded.sm}"
    padding: "2px 8px"
    typography: "{typography.label}"
  badge-working:
    backgroundColor: "{colors.state-working}"
    textColor: "{colors.surface}"
    rounded: "{rounded.sm}"
    padding: "2px 8px"
    typography: "{typography.label}"
  badge-done:
    backgroundColor: "{colors.state-done}"
    textColor: "{colors.surface}"
    rounded: "{rounded.sm}"
    padding: "2px 8px"
    typography: "{typography.label}"
  kpi-tile:
    backgroundColor: "{colors.surface}"
    rounded: "{rounded.lg}"
    padding: "16px 18px"
    typography: "{typography.metric}"
  card:
    backgroundColor: "{colors.surface}"
    rounded: "{rounded.lg}"
    padding: "16px 18px"
  table-header:
    backgroundColor: "#f1f5f9"
    textColor: "#475569"
    typography: "{typography.label}"
  sidebar:
    backgroundColor: "{colors.slate-sidebar}"
    textColor: "{colors.sidebar-fg}"
    padding: "18px 14px"
    width: "240px"
  filter-row:
    backgroundColor: "{colors.surface}"
    rounded: "{rounded.lg}"
    padding: "12px 14px"
---

# Design System: IT-Tools

## 1. Overview

**Creative North Star: "The Quiet Operator's Console"**

IT-Tools is the workstation of someone who handles 30 repair tickets a day and never wants to think about the tool — only the tickets. Every surface has to read at a glance: which ticket needs me now, which asset is about to expire, which staffer is overloaded. The system whispers when nothing is wrong and speaks up only when an operator's attention will move work forward. The aesthetic is closer to a hospital triage board than a SaaS dashboard — clean white surfaces, a slate sidebar that anchors identity, and saturated single-tone status badges that earn their place by signaling action.

The system explicitly rejects three things named in PRODUCT.md. **Google Sheets / AppSheet's cell-grid sprawl**: data lives in real cards and tables with hierarchy, never as a wall of equal-weight cells. **"Cool tools look cool dark" dark mode**: this is a daytime tool under office lighting; light theme is the only theme. **SaaS landing-page tropes**: no gradient text, no "01/02/03" eyebrows, no hero metric template. Decoration is the smell of a tool whose data isn't trusted.

**Key Characteristics:**
- Slate sidebar (cool, anchored identity) + cool near-white content surface (#f5f7fb)
- Sarabun-only typography — single Thai-aware family in weight contrast (400/500/600/700)
- Status as the only saturated color band (amber/blue/emerald) — never decorative
- Flat cards with hairline borders + a single tonal shadow — depth is structural, not theatrical
- Border-left as state indicator (KPI tiles, alert chips) — earned the exemption from the absolute ban because it's a coded signal, not decoration

## 2. Colors

A cool slate-and-paper palette anchored by a single accent (sky cyan) and three saturated state tones. Color carries semantics; surfaces stay neutral.

### Primary

- **Slate Anchor** (#1e293b → #0f172a gradient): The sidebar identity. The deepest, coolest, most committed surface in the system. Reads as institutional without being corporate, technical without being macho. Always paired with a 240-channel light text (#cbd5e1) and a single hot accent.
- **Sky Cyan Accent** (#38bdf8): The brand pin-point. Active nav state, sidebar brand icon, and the brightest indicator in the bar-chart fill gradient. Used sparingly — its rarity is the point.

### Secondary (state band)

- **Working Blue** (#3b82f6): "กำลังทำ" tickets, normal priority, info tone. Also the primary action color (buttons, links, focus rings).
- **Stalled Amber** (#f59e0b): "งานค้าง" tickets, high priority, warn tone. Earns attention; never used decoratively.
- **Done Emerald** (#10b981): "เสร็จแล้ว" tickets, success tone, KPI tile for resolved counts.
- **Danger Red** (#ef4444): Urgent priority, danger chips. Reserved for "now, not later" — never an idle accent.

### Tertiary (asset-type accent ring, deliberately wide)

A separate hue family for asset-type badges (PC blue / Notebook sky / Server purple / Network teal / Monitor pink / Printer orange / UPS yellow / Other slate). These don't carry semantic urgency — they help the operator scan a long asset list by category. **Type colors and state colors are not visually adjacent**; they live on different elements (badge on type column, badge on status column), so collision is by design impossible.

### Neutral

- **Ink** (#0f172a): The strongest body color; headlines, KPI metric values, hover-state text.
- **Body Text** (#1f2937): Default body. WCAG AA against #f5f7fb (≥ 7:1).
- **Muted** (#64748b): Captions, labels, footnotes. WCAG AA against white at body sizes.
- **Hairline** (#e2e8f0): Card borders, table dividers, filter-row trim. Always 1px; never decorative.
- **Content Background** (#f5f7fb): Cool near-white; a 0.005-chroma tint toward slate that keeps the body from reading as bleached printer paper.
- **Surface** (#ffffff): Card backgrounds, KPI tiles, table rows. The bright tier above the page bg.
- **Surface Hover** (#f8fafc): A barely-cooler tint for table-row hover and chip hover. Restraint over animation.

### Named Rules

**The One Accent Rule.** Sky cyan (#38bdf8) appears on **one element at a time** in any visual rectangle — the active nav link OR the brand icon OR a chart fill stop. Two visible cyan items in one viewport is a bug, not a feature.

**The State-Color Reservation.** Amber, blue, emerald, red are reserved for ticket / asset / priority state. They never decorate a heading, a button, a card background, or an empty illustration. If a non-state element is showing one of these hues, rewrite.

**The Cool-Tint Rule.** Every tinted neutral leans slate-cool (chroma toward hue 230-250). Warm-tinted near-whites (cream, sand, paper) are forbidden — they read as "AI editorial-warm" and conflict with the slate identity.

## 3. Typography

**Display Font:** Sarabun (with system-ui, -apple-system, 'Segoe UI', Tahoma fallback)
**Body Font:** Sarabun (same stack — single-family system)
**Label/Mono Font:** Sarabun in label config (no separate mono — this product has no code surfaces)

**Character:** Single Thai-aware sans-serif used across the whole system. Sarabun handles Thai glyph weight balance cleanly (no broken strokes at body size), and its Latin shapes are humanist enough to feel intentional without competing with the data. Hierarchy is built from **weight contrast (400/500/600/700)** and **scale steps ≥ 1.2 ratio**, never from font swaps.

### Hierarchy

- **Display** (600, 1.45rem ≈ 23px, 1.3 line-height): Page H1 — "Dashboard", "ใบแจ้งซ่อม", "ตั้งค่า". One per page, in the page header.
- **Title** (600, 1.15rem ≈ 18px, 1.35 line-height): Card titles, section headers, modal titles. Color: #334155 (one tone above body text — anchors the card hierarchy without competing with body).
- **Body** (400, 0.95rem ≈ 15px, 1.55 line-height): Default reading text. Color: #1f2937. Thai body must not drop below 14px on any breakpoint.
- **Label** (600, 0.82rem, 0.04em letter-spacing, uppercase only for ≤4-word table headers): Table column headers, small captions. Letter-spacing is the only place uppercase + tracking is allowed.
- **Metric** (700, 1.7rem, 1.1 line-height): KPI tile numbers only. Color: #0f172a (ink). The single place the system uses ≥700 weight and the largest type.

### Named Rules

**The Sarabun-Only Rule.** No second display face, no marketing serif, no condensed grotesque. The whole system carries weight + scale contrast in one family. Any addition reads as indecision.

**The 14px Thai Floor.** Thai glyphs below 14px lose stroke definition; body and label sizes are calibrated above that floor across all breakpoints. The mobile breakpoint reduces padding, not type.

**The No-Caps-Body Rule.** UPPERCASE is reserved for table column headers (≤4 words) with the `.04em` tracking. Sentences in caps, button labels in caps, or section headings in caps are forbidden — Thai script renders illegibly under caps treatment.

## 4. Elevation

A two-tier flat system: page surfaces lie flat on the body; cards lift exactly one tier with a single ambient shadow token. There is no z-axis theater — no glassmorphism, no nested cards, no layered modals beyond the standard backdrop + dialog pair. Depth conveys "this is a unit of content", not "this is dramatic".

### Shadow Vocabulary

- **Card Shadow** (`box-shadow: 0 1px 3px rgba(15, 23, 42, .06), 0 1px 2px rgba(15, 23, 42, .04)`): The single ambient shadow on cards, KPI tiles, filter rows, alert chips, dashboard carousel. Cool, low-opacity, almost imperceptible — its job is to lift the surface 1px off the page bg, not to dramatize.
- **KPI Hover Lift** (`box-shadow: 0 4px 12px rgba(15, 23, 42, .08); transform: translateY(-1px)`): The single hover treatment. State only, never resting. 120ms ease.
- **Carousel Shadow** (`box-shadow: 0 1px 3px rgba(15,23,42,.06), 0 4px 16px rgba(15,23,42,.04)`): Dashboard chart container only; a touch more diffuse to set it apart from KPI tiles above.
- **Login Card Drop** (`box-shadow: 0 20px 60px rgba(0,0,0,.25)`): Used **once** in the entire system — on the login card centered on a slate-gradient background. A single dramatic moment; never reused.

### Named Rules

**The Flat-By-Default Rule.** All resting surfaces lie at 1px elevation or 0. Lift is a hover/active-state response, never the default. Cards with no shadow at rest are wrong; cards with permanent dramatic shadow are also wrong.

**The No-Nested-Cards Rule.** A card may contain a table, a list, a form, but never another `.card`. Nested cards are always wrong (per impeccable's General rules, but doubly enforced here because the audit trail must read like a flat ledger).

## 5. Components

Components are quiet primitives with one clear job each. The signature components — KPI tiles, status badges, expiring asset rows, the print form — earn distinctiveness from their data role, not from decorative invention.

### Buttons

- **Shape:** 4px corner radius (Bootstrap default; the system uses btn-* utility classes).
- **Primary** (`.btn-primary`): #3b82f6 fill, white text, 8-14px padding, normal weight body type. Used for confirm-action and primary CTAs ("บันทึก", "เพิ่มอุปกรณ์").
- **Outline** (`.btn-outline-secondary` / `-primary`): Transparent bg with 1px border in the matching state color, body text in that color. Used for secondary actions ("กลับ", "ดูทั้งหมด").
- **Hover / Focus:** Bootstrap's default darken (≈12%) on hover; focus ring is the brand state-info blue at 25% alpha. No transform.

### Badges (the signature component)

- **Style:** Single-color saturated fill, white text, 4px radius, 2-8px padding, label typography (600 weight, 0.82rem).
- **States:** Ticket status (`bg-status-stalled` / `-working` / `-done`), priority (`bg-prio-low/normal/high/urgent`), asset type (eight type colors), asset status (5 lifecycle states).
- **Behavior:** Always inline next to the entity it labels. Never used as a navigation element. Never multi-line.

### KPI Tiles

- **Shape:** 12px radius, white fill, card shadow.
- **Structure:** Top-left icon at 1.6rem, label (muted, 0.85rem), big metric value (700, 1.7rem, ink), delta caption (muted, 0.8rem).
- **Border-left state indicator** (the one deliberate exception to impeccable's side-stripe ban): 4px border-left in `#cbd5e1` default, switched to danger/warn/info/success state color based on data. Earned because **the stripe IS the data signal**, not decoration. Stripes encoded with hues already in the state-color reservation.
- **Hover:** translateY(-1px) + the KPI hover-lift shadow. 120ms ease.

### Cards

- **Corner Style:** 12px (`.kpi`, `.table-wrap`, `.dashboard-carousel`) or 14px (`.dashboard-carousel`) radius.
- **Background:** Always `#fff` (surface token).
- **Border:** 1px solid `#eef0f4` hairline; combined with the card shadow, the card lifts 1px off the page bg.
- **Internal Padding:** 16-18px on desktop, 14px on mobile.

### Inputs / Fields

- **Style:** Bootstrap default `.form-control` / `.form-select` — 1px slate-300 border, 4px radius, white bg.
- **Filter-row context:** Inside a `.filter-row`, inputs flip background to `#f8fafc` (surface-hover) so the filter row reads as a single unit with the inputs slightly recessed.
- **Readonly** (the audit-source convention): `#f1f5f9` background, `#64748b` text, `cursor: not-allowed`. **All hardware fields on the asset form are readonly on the web** — the collector is the source of truth. The greyed-out tone is the visible promise to the operator that they can't break that data here.
- **Focus:** Bootstrap default blue focus ring (state-info at 25% alpha).

### Navigation (sidebar)

- **Style:** 240px wide sticky column, slate gradient bg (`#1e293b` → `#0f172a`), 18px vertical padding.
- **Brand:** 1.05rem 600 white with a 1.4rem sky-cyan icon — the only place sky cyan appears at rest.
- **Nav links:** 0.95rem 500 in sidebar-fg (#cbd5e1), 8px radius, 9-12px padding, 18px icon column.
- **Hover:** background `rgba(255,255,255,.06)` + white text.
- **Active:** background `rgba(56,189,248,.15)` (sky cyan at 15%) + white text — the **only place** the rule "active state = brand color" applies; the sidebar is the wayfinding anchor, so the brand color earns the visual.
- **Mobile** (<md): Hidden, revealed via Bootstrap offcanvas with a hamburger in `.mobile-topbar` (slate bg).

### Days-Until Pills (signature)

- **Shape:** 12px pill radius, 3-8px padding, 0.72rem 600 weight.
- **Color encoding:** `expired` (red on red-soft) / `soon` ≤30d (amber on amber-soft) / `warn` ≤90d (mustard on yellow-soft) / `ok` >90d (emerald on green-soft).
- **Use case:** The dashboard's slide-4 expiring-asset list. Each row reads "57 วัน · PC-12 · นาย ก. · 2026-08-01" — the pill is the first thing the eye lands on, by design.

### F-IT-01 Print Form (signature)

A dedicated print stylesheet for `/tickets/{id}/print`. Renders to A4 with @page rules, two bordered sections (`สำหรับผู้แจ้งปัญหา` / `สำหรับเจ้าหน้าที่ IT`), unicode checkbox glyphs for category/priority/result, doc-no header (F-IT-01, Effective Date, Rev.00), and signature lines. Reads identically to the org's existing paper form when printed. **The print page is the only surface in the system that uses paper-style dotted underlines and bordered sections** — this is a deliberate genre switch, not a violation of the quiet aesthetic.

## 6. Do's and Don'ts

### Do:

- **Do** carry status semantics through color only when it's the ticket-state badge, the KPI border-left stripe, the priority chip, or the days-until pill. State color = action signal.
- **Do** keep Sarabun as the only typeface across the whole system. Weight (400/500/600/700) plus scale carries every level of hierarchy.
- **Do** use border-left as a state indicator on KPI tiles and alert chips (the audited exception to the absolute side-stripe ban) — the stripe is encoded data, not decoration.
- **Do** keep readonly form fields visibly greyed (`#f1f5f9` bg + `#64748b` text + `cursor: not-allowed`) so the collector-owned fields look different from web-editable ones at a glance.
- **Do** keep tinted neutrals on the slate-cool side (chroma toward hue 230-250). Warm tints conflict with the slate sidebar.
- **Do** lift cards exactly 1px at rest. The KPI hover treatment (translateY(-1px) + 0 4px 12px shadow) is the entire "depth response" vocabulary.

### Don't:

- **Don't** reach for Google Sheets / AppSheet equal-weight cell grids. Data has hierarchy: a card containing a table, a table with a header row, a row whose first cell is the entity name.
- **Don't** ship a dark mode. This is a daytime office tool. "Cool tools look cool dark" is the named anti-reference from PRODUCT.md.
- **Don't** use SaaS-landing-page tropes: gradient text, "01/02/03" numbered eyebrows, hero metric templates, decorative cards-in-rows for "features".
- **Don't** add a second typeface. Sarabun-only is the rule. A geometric sans + Sarabun read as cluttered, not richer.
- **Don't** drop Thai body text below 14px on any breakpoint. Thai glyphs need vertical room that Latin doesn't.
- **Don't** use a state color (amber / blue / emerald / red) for decoration. State colors are reserved for status badges, priority chips, days-until pills, KPI stripes, and alert chips. If a heading or button is amber, rewrite.
- **Don't** nest cards. A card may contain a table, a list, a form — never another card. (Per impeccable general rules; doubly enforced here.)
- **Don't** introduce a brand color outside the slate + sky cyan + state band. New product surfaces use the existing color vocabulary or earn a new token via a DESIGN.md update.
- **Don't** animate layout properties. Hover lift uses transform; everything else is color/opacity transitions ≤200ms.
