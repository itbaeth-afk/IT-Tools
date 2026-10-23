# Telegram bot

> Split out of `CLAUDE.md` on 2026-10-23, content unchanged. A quoted
> section name like "see X" refers to a `## X` heading in one of the
> files in this folder; find it with `grep -rn "## X" docs/dev-notes`.

## Telegram bot (`/new` flow)

Key state machine in `telegram_bot.py`:

1. User sends `/new` → picks **category** (inline keyboard)
2. Bot shows **asset list** for that category with "✏️ พิมพ์ชื่ออุปกรณ์เอง" option
3. If manual → bot asks for device name (state `device_name`), then picks priority
4. If asset selected → picks **priority** directly — **ต่ำ (low) / ปกติ (normal) / ด่วน (high)**,
   all three, matching `Priority.ALL`
5. If priority = **ด่วน (high)** → bot asks for a due date via **buttons, not typing**
   (see "Due-date picker" below) — **mandatory, no skip button**.
6. Bot asks for **description** (state `description`), sent as a **brand-new message**
   (not an edit of the prior button screen — see "Description prompt" below) showing a
   summary of what was picked — **mandatory, no skip button**. Re-prompts in place
   (editing that same new message) if the trimmed text is under `_MIN_DESCRIPTION_LEN`
   (10, mirrors `ticket_new_submit()`'s server-side check on the web form so both
   channels hold reporters to the same bar).
7. Bot shows a **review screen** (`_confirm_new_ticket()`, state `confirm`) — everything
   picked so far (category, priority, device, due date, full description) plus two
   buttons: "✅ ส่งใบงาน" (`confirm_new` — actually calls `_create_ticket()`) and
   "❌ ยกเลิก" (`end` — ends the conversation outright; per user decision this does
   **not** loop back to re-collect answers, the user must type `/new` again to restart).
   No ticket exists until "✅ ส่งใบงาน" is tapped.
8. Bot calls `_create_ticket()` which sets `ticket.due_date` and `ticket.branch = emp.branch`

**Keyboard expiry**: all inline keyboards expire after 5 minutes (`_KB_TTL = 300`) —
kept at 5 minutes deliberately (confirmed with the user, not a bug to "fix" to 10).
`_kb_expires[f"{chat_id}:{message_id}"]` holds the expiry timestamp.
`send()` and `edit()` auto-register expiry when `reply_markup` has `inline_keyboard`.
`handle_callback()` checks expiry at the top and edits the message to "หมดอายุแล้ว" for late taps.

**The `end` callback always clears `_chat_state[chat_id]`.** Found missing
during the review-screen work: tapping "ยกเลิก" mid-flow (e.g. from the
due_date or description step, both of which wait for a plain-text reply)
used to leave the old `flow`/`step` sitting in `_chat_state` since only
the *expired-keyboard* path popped it. The next unrelated text message
the user sent then got silently reinterpreted as a reply to the
abandoned question. Any future early-return branch in `handle_callback`
that ends a `/new`-flow conversation must also pop `_chat_state`.

**Downtime from bot tickets** (set at close time by `ticket_resolve()`, not at creation):
same rules as web — high+due_date → `due_date 23:59 − created_at`, else `now − created_at`.

### Due-date picker (bot, "ด่วน" priority)

Replaced free-text `วว/ดด/ปปปป` typing entirely — that was error-prone in
production (2-digit years like `69` parsed via `strptime("%d/%m/%Y")` as
the literal year 69 AD; typing the Buddhist year straight in, e.g. `2569`,
got stored as literal Gregorian year 2569 instead of being converted,
producing a `downtime_minutes` on close of ~285 million — a ~543-year gap).
Now a 3-step button flow in `telegram_bot.py`:

1. `_ask_due_date_range()` (state `due_range`) — pick a day range: buttons
   `1-10` / `11-20` / `21-31` (`duer:<range_idx>`).
2. `_ask_due_date_day()` (state `due_day`) — pick the exact day within that
   range (`dued:<day>`).
3. `_ask_due_date_month()` (state `due_month`) — pick the month, Thai
   abbreviations `ม.ค.`…`ธ.ค.` (`duem:<month>`).

**Month picker only offers months in the CURRENT YEAR, from the current
month through December — not a fixed Jan-Dec grid, and (as of
2026-09-17) not a 12-month rolling window that wraps into next year
either.** Two real production reports, in sequence:

- **First (fixed 2026-09-01)**: the month step used to show all 12
  months regardless of the current date, so picking an already-passed
  month (e.g. "ม.ค." while today is September) silently rolled forward
  to **next year's** January via `_resolve_due_date()`'s own rollover
  logic — a "ด่วน" ticket meant to be urgent ending up with a deadline
  ~4 months away, with no indication that happened. Fixed by building a
  rolling 12-month window starting at the current month, wrapping into
  next year near December.
- **Second (fixed 2026-09-17)**: the rolling window above fixed the
  first bug but introduced a new confusion the user reported directly —
  near the end of the year the button list mixed in several next-year
  months, and the button label (`ม.ค.`/`ก.พ.` etc.) never shows which
  year it means, so a reporter had no way to tell "this ม.ค." (next
  year, ~a few months away) apart from what looks like the exact same
  button shown any other month of the year. Fixed by restricting the
  window to the current year only: `_ask_due_date_month()` now walks
  `range(today.month, 13)`, keeping only months where
  `date(today.year, month, day) >= today` (the already-chosen `day`
  from step 2 might not even exist in a given month, e.g. 31 in April —
  skipped via the same `ValueError` catch `_resolve_due_date()` already
  uses). Every button shown can therefore only ever mean the current
  year — no ambiguity left to resolve.
- **Fallback for the one case where the current year genuinely has no
  valid month left**: if today is December and `day` has already
  passed within it, `valid_months` from the current-year walk is empty
  — `_ask_due_date_month()` then searches `range(1, 13)` against
  `today.year + 1` and takes the first match, so the keyboard is never
  empty. This is the only path that can still offer a next-year month;
  it's unavoidable since there is no other valid occurrence to offer.
  `_resolve_due_date()`'s own rollover logic resolves it to next year
  correctly either way once tapped.

**Year is never asked or typed.** `_resolve_due_date(day, month)` builds
the date against the current year, rolling forward to next year if that
day/month has already passed this year (e.g. picking January while today
is December means next January, not an error). Returns `None` — for a
day that doesn't exist in that month (e.g. 31 in April, or 29 Feb on a
non-leap year, including after the rollover) — which bounces the flow
back to step 1 (`_ask_due_date_range` with an inline `⚠️` error), same
re-prompt-in-place convention as every other mandatory step in this flow.
Every place the due date is shown to the reporter (`_ask_description`,
`_confirm_new_ticket`, `_create_ticket`'s success message) renders it
through `_buddhist_date()` (adds 543 to the year for display) — the
internal `due_date_str`/`due_date_obj` stays Gregorian dd/mm/yyyy
throughout, since that's what `_create_ticket()` parses and what
`Ticket.due_date` stores.

### Description prompt (bot)

`_ask_description(..., new_message=True)` sends the "พิมพ์รายละเอียดปัญหา"
prompt as a **brand-new Telegram message** the first time this step is
reached (from the due-date month picked, or directly from priority
normal/low) instead of editing the prior button screen in place — found
in review that editing in place made it easy to miss that a typed reply
was now expected, since it looked like just another button screen. The
caller must also strip the prior message's keyboard first
(`reply_markup={"inline_keyboard": []}`) so its buttons don't stay live
after the flow has moved on. Validation re-prompts (description too
short) pass `new_message=False` (the default) and edit that same new
message in place — they must NOT send yet another new message each retry.

### Ticket history hides internal events (bot `/status` → "ดูประวัติทั้งหมด")

The `history:<ticket_id>` callback in `handle_callback()` only shows
`EventType.CREATED`, `STATUS_CHANGED`, and `COMMENT` events to the
reporter — `ASSIGNED`/`CLAIMED`/`REASSIGNED` (auto-assign/round-robin,
claim, manual reassign) are internal staffing housekeeping and are
**filtered out entirely**, not just reworded. These events' `note` text
also contains raw internal language ("Auto-assigned (round-robin) to
...") that violates "UI text conventions" above if shown as-is.
`STATUS_CHANGED` renders `from_status`/`to_status` through `STATUS_LABEL`
(never the raw enum value). Don't re-add assignment events to this view
or translate them in place — the reporter has no use for who-picked-up-
the-work-and-how, only what happened to their own ticket.

### Priority (`Priority` in `models.py`)

Only 3 levels exist: `LOW` / `NORMAL` / `HIGH` (`Priority.ALL`), Thai labels in
`Priority.LABELS` (ต่ำ / ปกติ / ด่วน). **`URGENT` was removed** — it was never
actually reachable from any real UI (the bot only ever offered
normal/high; the web `ticket_new.html` form only ever offered
normal/high; the only place a raw "urgent" string could have been typed
was the free-text `PRIORITIES` `<select>` in Settings → หัวข้อแจ้งซ่อม, and
no `TicketTopic`'s `priority` is actually wired into any ticket-creation
path yet) — confirmed zero `Ticket`/`TicketTopic` rows had it before
removal. Don't re-add it.
- **Any template showing a priority value to a user must go through
  `PRIORITY_LABELS.get(p, p)`** (injected in `ctx()`, same pattern as
  `STATUS_LABELS`) — never render `{{ ticket.priority }}` raw. This was
  found broken (raw "low"/"normal"/"high"/"urgent" shown in English) in
  the priority badges on `ticket_detail.html`, `tickets_list.html`,
  `dashboard.html`, and `settings.html`'s topics table, plus the filter
  `<select>` on `/tickets` and the priority `<select>` on both topic
  modals in Settings — all fixed to use `PRIORITY_LABELS`. `TICKET_CATEGORIES`
  has the same raw-value bug in the same two topic modals (category
  `<select>`s) and in the topics table — not fixed yet, flagged for a
  future pass since it wasn't part of the priority cleanup. The bot's
  `_format_ticket()` (shown from `/status` → view a ticket) had the same
  bug too — since fixed to use `_prio_display(t.priority)`.
- `telegram_bot.py`'s Telegram-side priority label lookups (`_render_outbox`,
  `_enqueue_new_ticket_admin_pings`, `_ask_description`) all read from the
  same `Priority.LABELS` / `_PRIO_EMOJI` — don't reintroduce a separate
  hardcoded `_PRIORITY_LABEL` dict that can drift out of sync.
- Printed F-IT-01 (`ticket_print.html`) still only has 2 physical
  checkboxes ("ปกติ" / "ด่วน ภายในวันที่") — `low` groups under "ปกติ"
  (`ticket.priority in ['normal', 'low']`), matching the original paper
  form's layout, which has no 3rd box. Don't add one.

## Due date uses Thai time (2026-10-23)

Real user report: picked day 22 on 22 Oct, but the month buttons offered only
พ.ย.–ธ.ค. The month logic itself was correct (re-run with "today = 22 Oct"
gives ต.ค./พ.ย./ธ.ค.); the only way to get พ.ย.–ธ.ค. is the bot believing it
was already the 23rd. `_ask_due_date_month()` / `_resolve_due_date()` now use
`_thai_today()` (fixed UTC+7, Thailand has no DST) instead of `date.today()`,
and the month prompt shows "วันนี้: dd/mm/พ.ศ." so a wrong server date is
visible to the reporter. Also worth checking on the server: `docker compose
exec app date`, and that no second copy of the app (old host, a dev machine)
is polling the same bot token — two pollers split updates between them.
