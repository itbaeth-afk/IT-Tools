# Notifications (bell + Telegram mirror)

> Split out of `CLAUDE.md` on 2026-10-23, content unchanged. A quoted
> section name like "see X" refers to a `## X` heading in one of the
> files in this folder; find it with `grep -rn "## X" docs/dev-notes`.

## Notification model

Two parallel channels, mirrored:

- **`NotificationOutbox`** table → Telegram (bot worker drains every
  ~25s in `_drain_outbox()`).
- **`Notification`** table → web bell (rendered in `_topbar.html`).

When admin notifications fire (new ticket, asset pending), both
channels get the same text. See `_enqueue_new_ticket_admin_pings()`.

Web `Notification.link` is followed automatically when the bell row
is clicked → user lands on the relevant page.

**Quick-claim ("รับงาน") button on a bell row**: `ctx()` in `web.py`
computes `topbar["claimable"]` — a `{Notification.id: Ticket.id}` dict —
by taking the `Ticket.id` out of each recent notification's `/tickets/{id}`
`link` and checking that ticket's **live** current state (`STALLED` +
`assigned_user_id IS NULL`), not the notification's frozen-at-send-time
meaning. This matters because a pool-broadcast "new ticket" notification
(`_enqueue_new_ticket_admin_pings()`'s self-pull branch) goes out to
*every* eligible admin identically — by the time any one of them opens
the bell, another admin may have already claimed it, so the button must
only appear when the ticket is still actually up for grabs.
`_topbar.html` renders the button (`POST /tickets/{id}/claim`) only for
notification rows present in `topbar.claimable`. The route
(`ticket_claim()` in `web.py`) always claims **for the logged-in user**
(no target picker, unlike `/assign`) via `assignment.claim_ticket()` —
previously-dead code with no caller anywhere in the app before this.
`claim_ticket()` already guards the race (raises `ValueError` if another
admin's `assigned_user_id` beat this one there); the route catches that
and flashes "งานนี้มีคนรับไปแล้ว" instead of a stack trace. Scoped to the
web bell only, not the Telegram side — admins monitoring Telegram get
their own dedicated `TICKET_CREATED_ADMIN` push per
`_enqueue_new_ticket_admin_pings()`, which is a separate flow with no
"claim" button of its own (not part of this feature).

**Auto-cleanup**: read notifications older than 30 days are deleted
automatically by the warranty checker thread (runs every 24h). Unread
notifications are never auto-deleted.

**Warranty/AV notifications**: `_warranty_checker_loop()` in `main.py`
fires one notification at T-3 days and one at T-0 (expired) per asset.
Deduplication checks `(Notification.kind, .link, .title)` against what's
already been sent for that asset before inserting — `title` alone
already differs deterministically between the T-3 and T-0 wording, so
no extra marker is needed. **Do not go back to embedding a `[dedup:...]`
tag inside `body`** — that used to leak the literal tag text into what
the admin actually reads on both the bell and (now) its Telegram mirror,
e.g. "...จะหมดอายุในอีก 3 วัน [dedup:antivirus_expiring_34_3d]". The person
identifier shown (`who`) is the asset's **employee name + department**
(e.g. "ปนัดดา QC") when the asset has an owner, falling back to
`pc_name`/`device_code`/`serial_number` only for unowned stock assets —
not the machine's `pc_name`, which used to be shown even for
owned assets and read as meaningless internal jargon to an admin
skimming the bell.

**Generic bell → Telegram mirror (`User.notify_telegram`)**:
`web_notify()` (`assignment.py`) mirrors *every* web bell notification
it creates to Telegram as a `NotificationKind.BELL_MIRROR` /
`NotificationOutbox` row — title + body verbatim, no per-kind template —
gated on three conditions all being true for that specific recipient:
`User.is_active`, a linked `User.telegram_chat_id`, and
`User.notify_telegram` checked. `notify_telegram` defaults `True` in the
DB column, so a freshly created account (or any account before this
column existed) keeps behaving exactly as before. Toggled per-account
via the "รับแจ้งเตือน Telegram" column on `/settings?tab=staff`
(`/users/{id}/toggle-notify-telegram`) — disabled in the UI whenever
that user has no `telegram_chat_id` linked, since there's nowhere to
send it.
- Pass `mirror_telegram=False` to `web_notify()` at any call site that
  already arranges its own dedicated, differently-formatted Telegram
  push for the same event — currently `assign_new_ticket()`'s
  round-robin-assignee call and `_enqueue_new_ticket_admin_pings()`'s
  pool-broadcast call, both of which already add a nicely-templated
  `NotificationKind.TICKET_ASSIGNED`/`TICKET_CREATED_ADMIN` outbox row
  (with `kb_ticket_actions` buttons) for that same recipient a few lines
  earlier in the same request. Passing the default `True` there too
  would double-send: one nicely formatted message, one generic
  bell-mirror echo of the same event.
- **This flag never affects the employee-facing channels** —
  `enqueue_status_notification()` (ticket status → reporter) and
  `_enqueue_new_ticket_admin_pings()`'s own unconditional
  `NotificationOutbox` add (new ticket → assignee/pool, regardless of
  `notify_telegram`) are untouched by design. An admin unchecking
  "รับแจ้งเตือน Telegram" opts out of the generic mirror (asset-pending,
  warranty/AV, ticket reassigned-to-them, ticket status change on a
  ticket they're the assignee of) but still gets pinged normally the
  moment a new ticket actually lands on them — that path was a deliberate
  prior design decision ("notifications must arrive on both channels")
  and stays ungated.

DB migration (run once on each environment):
```bash
docker compose exec db psql -U itasset -d itasset -c "
ALTER TABLE users ADD COLUMN IF NOT EXISTS notify_telegram BOOLEAN DEFAULT TRUE NOT NULL;
"
```
