# Endpoint Smart Guard (Electron dashboard + service)

> Split out of `CLAUDE.md` on 2026-10-23, content unchanged. A quoted
> section name like "see X" refers to a `## X` heading in one of the
> files in this folder; find it with `grep -rn "## X" docs/dev-notes`.

## Endpoint Smart Guard: single unified program (Phase 1 — asset sync folded in)

### Status checkpoint (2026-08-29) — read this first when resuming

**Naming note, read this before anything else in this section**: the
page Phase 1 originally shipped as **"Asset Sync"** was **renamed to
"System Info"** later the same session, at the user's request — real
code change, not just a doc update
(`en.json`/`th.json`'s `nav.assetSync`/`assetSync.title` strings; the
underlying route `/asset-sync`, component `AssetSyncPage.tsx`, IPC
channel names (`assetSync:*`), and shared types
(`@shared/assetSync`) were deliberately **left unchanged** — this was a
display-label change only, not an internal rename, to avoid unnecessary
churn for what's purely a UI naming decision). Its sidebar **position**
was also briefly moved to the very top (above Dashboard), then reverted
back to its original spot — see "Current sidebar order" below for where
it actually landed. **"System Info" now refers to this page — the
Phase 1 hardware-info/asset-sync-to-server page — not a new page for the
Windows Config work below.** An earlier version of this checkpoint used
"System Info" to name the
*Windows Config* redesign instead; that's superseded by this rename and
was wrong the moment this naming collision was noticed — Windows Config
does not get its own top-level nav page at all anymore, see below.

**Phase 1 (asset sync folded into the dashboard, now labeled "System
Info"): shipped and tested, not committed yet.** See "What was actually
built this session" below for the full list — new `assetSync/*`
main-process modules (WMI info gathering, `/exec` HTTP client, RSA
server-authenticity check ported to Node) plus the page itself. `npm run
typecheck`/`build` both pass; the backend plumbing was exercised for
real against a local dev backend and (for the RSA check specifically)
against the real production backend. Not yet click-tested in a real
running Electron window (no GUI display available this session).

**Phase 2 (Windows Config, redesigned as deep-links): built and tested,
not committed yet.** See "Phase 2 design — Windows Config, redesigned as
deep-links" below for the complete, finalized item-by-item table this
was implemented from — every open question that table once had was
resolved through direct back-and-forth with the user before this was
built, including two items empirically verified for real on the actual
target Windows 11 machine in an earlier session (not just remembered
from the old PowerShell code):
- Item 4 (Display Language): confirmed to drop the old "set as display
  language" radio buttons entirely — `ms-settings:regionlanguage` alone
  is the whole button now.
- Item 5 (Input Hotkey): the classic `rundll32.exe
  shell32.dll,Control_RunDLL input.dll` route was actually run on this
  machine and confirmed **broken** on this Windows 11 build (process
  launches, no window ever appears). `ms-settings:typing-advanced` was
  run and screenshot-verified to open the correct page instead — that's
  the one to implement.
- **Placement, decided last and superseding every earlier note in this
  checkpoint that said otherwise**: Windows Config does **not** get its
  own sidebar entry at all. It becomes a **new tab inside the existing
  Settings page**, labeled **"Windows Setting"** (English term, used
  verbatim in both `en.json`/`th.json`, same convention as "Auto
  Queue"/"Manual Queue" on the web backend's own Settings page — see
  "โหมดรับงาน" in this file). This was a deliberate simplification once
  "System Info" claimed the "new top-level nav page" slot instead.

**What was actually built, matching the design table exactly:**
- **`client/dashboard/src/shared/windowsSetting.ts`** — the shared
  `WindowsSettingDeepLink`/`WindowsSettingResult`/`WingetDoneResult`
  types and the `WindowsSettingApi` contract, following the exact same
  shape as `shared/assetSync.ts`/`shared/processControl.ts`. Added to
  `AppApi` in `shared/api.ts` as `windowsSetting`.
- **`client/dashboard/src/main/windowsSetting/windowsSettingService.ts`**
  — items 1/2/4/5/6 are `shell.openExternal()` against a
  `DEEP_LINK_URIS` map (`ms-settings:about` /
  `ms-settings:delivery-optimization` / `ms-settings:regionlanguage` /
  `ms-settings:typing-advanced` / `ms-settings:dateandtime`) — no
  admin/elevation code in this app for any of them. **Item 5's URI was
  later corrected to `ms-settings:typing`** after a real user reported it
  broken on a different real machine — see "Things to NOT do" for the
  full story; don't revert to `typing-advanced`. Item 3 (`control.exe
  intl.cpl`) and item 7 (`netplwiz.exe`) go through `execFile()` instead,
  since neither is a `ms-settings:` URI. Item 8 (winget) uses
  `child_process.spawn()` (not `execFile`, since this needs incremental
  streaming, not one buffered result) with the exact args from the
  design table (`upgrade --all --include-unknown --silent
  --accept-package-agreements --accept-source-agreements`), forwarding
  `stdout`/`stderr` chunks and the exit code out via two callbacks the
  service exposes (`setWingetListeners`). Item 10 (SmartCleanAI) spawns
  a `detached` + `unref()`'d `powershell.exe -NoExit -Command
  "& ([scriptblock]::Create((irm 'https://debloat.raphi.re/')))"` — a
  real, visible console window independent of this app's own lifetime,
  same command the old PowerShell dialog used.
- **`main/index.ts`** — `windowsSettingService` instantiated in
  `whenReady()` alongside the other services, its winget
  output/done callbacks wired to `mainWindow?.webContents.send(...)`
  (the same push-event pattern `monitoring:event`/
  `processControl:status-changed` already use — there was no prior
  `spawn()`-plus-streaming-IPC precedent anywhere in this app, so this
  is the first one). `registerIpcHandlers()` gained six
  `windowsSetting:*` channels.
- **`preload/index.ts`** — the matching `windowsSetting` block on the
  exposed `api` object, including `onWingetOutput`/`onWingetDone`
  subscriptions following the same listener/unsubscribe idiom as every
  other push-event API in this file (e.g. `usbControl.onStatusChanged`).
- **`client/dashboard/src/renderer/src/components/settings/
  WindowsSettingTab.tsx`** — new component, one card for the 7
  deep-link items (icon + title + description + "Open" button, per-item
  inline error text on failure), one card for winget (Run button,
  scrolling terminal-style output panel capped at 500 lines, done/error
  status), one card for SmartCleanAI (Run button → inline Yes/No confirm
  — kept deliberately, unlike the deep-link items, matching the design
  table's explicit call-out that item 10 does not get to skip
  confirmation the way item 8 does).
- **`SettingsPage.tsx`** — this page had no tabs at all before; added a
  local `useState<'general' | 'windowsSetting'>` tab switcher (same
  hand-rolled button-pair pattern `LogsPage.tsx` already uses for its
  own `activity`/`programs` tabs, since there's no shared `Tabs`
  component in this app to reuse) with every pre-existing card now
  living under the `'general'` tab and `<WindowsSettingTab />` rendered
  under `'windowsSetting'`.
- **i18n**: `settings.tabs.general`/`settings.tabs.windowsSetting` (the
  latter is the literal string "Windows Setting" in both `en.json` and
  `th.json`, confirmed in the design as an English term kept verbatim,
  same convention as "Auto Queue"/"Manual Queue" on the web backend) and
  a new top-level `windowsSetting.*` block for every item/winget/
  smartClean string, added to both locale files in the same nesting
  position.

**Tested**: `npm run typecheck` and `npm run build` both pass clean.
**Not tested**: an actual click-through in a running Electron window (no
GUI display available this session) — confirm the deep-link buttons
really open the right Windows page, winget's output actually streams
live, and the SmartCleanAI confirm-then-launch flow works, on a real
machine before relying on this.

### Real production bug (2026-09-07): SmartCleanAI's "Run" did nothing — switched to a bundled local script

**Reported by the user**: clicking Run (item 10) after confirming did
nothing visible — no console, no error, no window. Root cause: the
command was `irm https://debloat.raphi.re/ | iex`-shaped (`powershell.exe
-NoExit -Command "& ([scriptblock]::Create((irm '...'))"`) — a live
"download a remote script and execute it" pattern, which is exactly what
Windows Defender/EDR/AMSI heuristics commonly kill on sight (same class
of concern already documented for Endpoint Control's abandoned
LocalSystem-polling design — see "Phase 3, first attempt (superseded)").
No error surfaced either way, since `runSmartClean()` never attached an
`error` listener to the spawned child — an async spawn failure would
have silently thrown and could have crashed the whole main process
(Node's default behavior for an unlistened `EventEmitter` 'error' event),
not just failed quietly.

**Fixed**: `Win11Debloat.ps1` (the actual tool behind `debloat.raphi.re`
— confirmed by fetching and reading it: that URL is itself just a
bootstrapper that downloads the full repo zip from GitHub via
`Invoke-RestMethod` and unzips it before running, so bundling *that* file
alone would not have removed either the network dependency or the
download-and-execute pattern) plus its `Config`/`Regfiles`/`Scripts`/
`Schemas`/`Assets` support folders are now vendored directly into the
repo at `client/dashboard/resources/win11debloat/` (from the "Source
code (zip)" GitHub release asset, ~1.6MB) and shipped via
`electron-builder.yml`'s new `extraResources` entry
(`resources/win11debloat` → `win11debloat`, landing at
`process.resourcesPath/win11debloat` in the packaged app — outside the
asar, since `powershell.exe` as an external process has no notion of
Electron's asar virtual filesystem and needs a real file on disk).
`windowsSettingService.ts`'s `runSmartClean()` now spawns
`powershell.exe -NoProfile -ExecutionPolicy Bypass -File
<bundled path>` (not `-Command`, so `$PSScriptRoot`-relative references
to the support folders resolve correctly) instead of the remote
`irm | iex`, checks `existsSync()` first, and attaches a no-op `error`
listener on the child so a spawn failure can never take the whole app
down. `main/index.ts` resolves the bundled path (`app.getAppPath()` in
dev, `process.resourcesPath` when packaged) and passes it into
`WindowsSettingService`'s constructor. `installer.iss` needed **no
change** — its existing `Source: "...\dist\win-unpacked\*"` recursive
copy already picks up the new `resources\win11debloat\` folder
automatically.

**Tradeoff, accepted**: the org now owns updating the bundled script by
hand instead of always getting whatever's live upstream — judged worth
it for reliability (no network dependency at click time, no more
"download-and-execute" pattern for AV/EDR to flag) and for pinning a
known-good version instead of trusting an unpinned shortlink (this was
already flagged as the one deliberate risk in this item's own original
design writeup, above).

**Tested**: `npm run typecheck`/`npm run build` pass clean; a full
`npm run dist:win` confirmed `dist\win-unpacked\resources\win11debloat\`
contains the real files and the compiled `out/main/index.js` references
the new path/error-handling code; a full `ISCC.exe client\installer.iss`
compile (after a fresh `dotnet publish` for process-control-service)
succeeded and visibly compressed every `win11debloat\*` file into the
resulting `ITAssetSync-Setup-v5.3.exe`. **Not tested**: actually clicking
Run in a live installed app (no GUI display this session) — confirm on a
real machine that Win11Debloat's own GUI opens correctly from the
bundled copy.

**Goal, confirmed explicitly with the user**: stop shipping two separate
programs (the WPF/PowerShell collector `ITAssetSync.exe` and the
Electron dashboard `Endpoint Smart Guard.exe`) and fold the collector's
asset-sync duty into the dashboard, so IT only ever installs/runs one
program per machine (the Phase 5 bundled installer already puts both on
disk together — this phase is about not needing two separate windows/
logins to actually use them). Confirmed decisions, in order:

1. **Brand: "Endpoint Smart Guard"** — the unified app keeps the
   dashboard's existing identity, not "IT Asset Sync". "IT Asset Sync"
   stays the name of the *backend platform* (the FastAPI + web dashboard)
   and of the still-separately-distributable collector `.exe` for orgs
   that don't want Endpoint Control at all (see "Endpoint Control" Phase
   5's "Common tasks" reversal note).
2. **No per-user backend login.** The unified app's entry gate stays
   exactly what it already was — the dashboard's own local admin
   password (`LockManager`/`LockScreen`, unchanged, offline-capable).
   **This was a deliberate reversal mid-design**: the first draft of this
   plan proposed replacing `LockScreen` with a real `POST
   /api/auth/login` screen (backend user accounts, Bearer token caching
   — the same model `ITAssetSync.ps1`'s `Show-LoginDialog`/
   `Ensure-LoggedIn` already use). The user explicitly rejected that:
   keep BrokenHart's own local-password gate ("ไม่ต้องดึงไอดีจาก server
   แล้ว"). Asset-sync-to-server security instead comes from two things
   that were already proven, human-credential-free mechanisms elsewhere
   in this codebase:
   - The same shared static `API_TOKEN` (Phase A auth, see "Authentication
     model") the websocket (`/api/endpoint/ws?token=...`) already uses —
     one "Central server" Settings card (`EndpointBridgeConfigService`)
     now covers *both* the websocket connection and asset-sync HTTP
     calls, since they're the same secret on the same backend.
   - The RSA server-authenticity check (`Test-ServerSignature` in
     ITAssetSync.ps1, see "Server-authenticity signing" above), ported to
     Node — `client/dashboard/src/main/assetSync/serverAuth.ts`. Same
     algorithm exactly: a 32-byte random nonce, `POST
     /api/auth/verify-server`, verify the returned signature (RSA
     PKCS1v15 + SHA256) against an embedded public key, skip the check
     entirely for `localhost`/`127.0.0.1`. The public key
     (Modulus/Exponent, copied verbatim from `client/config.json`) is
     hardcoded as a plain TS constant, committed to git — **this is safe
     precisely because it's the public half of the key pair, not a
     secret** (see "Server-authenticity signing"'s own explanation of why
     these two values are safe to share). **Verified against the real,
     live production backend** (`https://it-tools.bitsoft.app`), not just
     against a mock: a real nonce/signature round-trip verified `true`,
     and a deliberately-corrupted signature byte verified `false` —
     confirms the Node port is byte-for-byte compatible with the
     PowerShell original and with what's actually deployed.
   - **Known, accepted tradeoff**: the old Bearer-token/user-login path
     (Phase B) gave `/exec` submissions a real per-user audit trail
     (`AssetHistory.actor` = the logged-in username, not just
     `"legacy"`). Going back to Phase-A-only for this app's submissions
     loses that — every submission from this app is attributed to
     `"legacy"` in the audit trail, the same as it always was for a
     collector build that never logged in. This was surfaced to the user
     as a known consequence of the "no login" decision, not silently
     dropped.
3. **Windows Config dialog (`Show-SystemSettingsDialog`, ~800 lines, 10
   items) is explicitly Phase 2, not in scope yet.** Porting 10 items of
   registry/DISM/sc.exe/winget/local-account-password Windows admin
   tooling into Node/Electron is a much larger effort than the
   login+asset-sync+dashboard consolidation and was deliberately deferred
   — confirmed with the user. **`ITAssetSync.ps1`/`ITAssetSync.exe` are
   untouched and still fully functional standalone** — nothing was
   deleted from them; this phase is purely additive on the dashboard
   side. An org that only needs Windows Config today keeps using the old
   `.exe` for that until Phase 2 ships.

### What was actually built this session

- **`client/dashboard/src/main/assetSync/serverAuth.ts`** —
  `isServerAuthentic(apiBaseUrl)`, the Node port described above. Uses
  Node's built-in `crypto` (`createPublicKey` with a JWK import of the
  raw Modulus/Exponent — base64 standard converted to base64url — then
  `verify('RSA-SHA256', ..., { padding: constants.RSA_PKCS1_PADDING })`).
  No new npm dependency needed.
- **`client/dashboard/src/main/assetSync/assetInfoService.ts`** —
  `getAssetSystemInfo()`, a near-verbatim port of `Get-SystemInfo` from
  `ITAssetSync.ps1` (same WMI classes, same CPU-generation regex
  heuristics, same brand/model fallback chain, same combined
  `"type size [SN: serial]"` storage string) via the same
  spawn-`powershell.exe`-and-parse-JSON technique
  `systemInfoService.ts`'s `getHardwareInfo()` already uses — kept as a
  **separate** function/script rather than extending `getHardwareInfo()`,
  since the two serve different consumers with different schemas (the
  dashboard's own "device info" panel vs. this asset-sync form) and
  merging them would have made `getHardwareInfo()`'s existing callers
  carry fields they don't need. **Verified with real WMI output on this
  real machine** (not just code review) — correctly read the real BIOS
  serial, both NVMe drives with serials, and derived `CPUGen: "GEN 13"`
  from a real "13th Gen Intel(R) Core(TM) i5-13420H" string.
- **`client/dashboard/src/main/assetSync/assetSyncClient.ts`** — the
  `/exec` HTTP client (`getOptions()`/`getAsset(serial)`/`submit(data)`),
  matching `platform/backend/app/routers/legacy.py`'s contract exactly
  (POST body `{token, action, ...}`, `action: "submit"`'s `data` object
  keyed by the same PascalCase names as `FIELD_MAP`). Calls
  `isServerAuthentic()` once per configured URL (cached, invalidated on
  config change) rather than before every single call — same
  once-per-session cadence `Ensure-LoggedIn`'s one-time
  `Test-ServerAuthentic` call already uses, not a per-request tax.
  Shares `EndpointBridgeConfigService` (the same apiBaseUrl/apiToken the
  websocket bridge uses) rather than a second config store.
- **`client/dashboard/src/shared/assetSync.ts`** — the shared types
  (`AssetSystemInfo`, `AssetSyncOptions`, `ExistingAssetRecord`,
  `AssetSubmitData`, `ExecResult<T>`), following the same
  shared-types-not-defined-in-main pattern as `shared/processControl.ts`.
- **New IPC surface** (`assetSync:get-system-info`/`get-options`/
  `get-asset`/`submit`) wired in `main/index.ts` and `preload/index.ts`,
  exposed as `window.api.assetSync.*`.
- **`client/dashboard/src/renderer/src/pages/AssetSyncPage.tsx`** — new
  page, new sidebar nav entry, second position right after Dashboard.
  Shipped first as "Asset Sync"; **renamed to "System Info"** later the
  same session — see the "Naming note" at the top of this section. Its
  position was also briefly moved to the very top of the sidebar (above
  Dashboard), then explicitly moved back to its original second-position
  spot per a follow-up request — **final, current order: Dashboard →
  System Info → App & Web Tracking → Process Control → USB Control →
  Logs → Settings.** Component file name, route (`/asset-sync`), and IPC
  channel names were deliberately left unchanged through all of this;
  only the nav label/page title string changed. `Laptop` icon kept as-is.
  On mount: fetches hardware info + `getOptions()` in parallel, then
  `getAsset(serial)` to check for an existing owner.
  - **Existing-owner lock, ported from the WPF form's behavior**: if the
    asset already has a `User`, the entire form is replaced with a
    locked notice naming the current owner + department — no edit
    fields, matching `ITAssetSync.ps1`'s "machine already has owner in
    backend → whole form locked" rule exactly (see "PowerShell quirks" →
    submit-button rules).
  - **Employee auto-fill-and-clear, ported from the same bug-fix this
    codebase already has documented** ("PowerShell quirks" →
    "Employee dropdown selection must always overwrite Email/Phone/
    Telegram ID/Dept/Branch... clearing them when the newly-picked
    employee has no value on file") — `handleEmployeeBlur()` always
    overwrites Department/Branch/Email/Phone/TelegramChatId from the
    matched employee, including clearing to `''` when the employee has
    no value, never leaving the previous selection's stale text in
    place. Uses a native `<input list="...">`/`<datalist>` (matching this
    app's own already-established "server-rendered `<datalist>`, not
    custom JS autocomplete" convention used elsewhere for exactly this
    kind of "suggest from a list, but allow typing something new" field)
    rather than reimplementing WinForms `AutoCompleteMode.SuggestAppend`.
  - **Submit-button enable rule ported exactly**: enabled when
    `stockOnly` is checked, or when an employee name is typed — matches
    `ITAssetSync.ps1`'s documented submit-button rules verbatim.
  - **Stock-only / no-expiry checkboxes** mirror the WPF form's
    `cbStock`/`cbNoExpiry` semantics (stock disables the person fields
    and sends them empty; no-expiry sends `AVExpireDate: ''`, which
    `_apply_asset_form`/`_submit` already treat as "clear the field").
  - Handles `ownership_conflict` (shows the server's own conflict
    message), `not_configured` (Central server never set up), and
    `server_not_authentic` (network or signature failure — same generic
    wording either way, matching `Test-ServerAuthentic`'s
    never-reveal-which-check-failed principle) as distinct,
    user-visible states.
- **New i18n keys** (`nav.assetSync`, `assetSync.*`) in both
  `en.json`/`th.json`. The existing "Central server" Settings card's
  description text was updated to mention asset registration, not just
  Endpoint Control, since it's now genuinely dual-purpose.

**Tested**: `npm run typecheck` and `npm run build` both pass clean.
The full main-process pipeline (`getAssetSystemInfo()` →
`AssetSyncClient.getOptions()`/`getAsset()`/`submit()`) was exercised for
real against a local dev backend (`http://127.0.0.1:8765`, a real
temporary SQLite DB) via `tsx` — real WMI hardware info was fetched, a
real employee was resolved/created via `submit()`, and a follow-up
`getAsset()` correctly reflected the update. `isServerAuthentic()` was
additionally verified against the real production backend (see above).
**Not tested**: the actual React page in a running Electron window (no
GUI display available this session to click through/screenshot) — the
backend plumbing feeding it is proven correct, but the page's own
rendering/interaction was only confirmed via a clean production build,
not a live click-through. Confirm the page renders and the full
click-through (fill form → submit → see it reflected in `/assets/inbox`
on the web dashboard) on a real machine before relying on it.

### Real production bug (2026-08-31): a dead server connection blanked the whole System Info page

**Reported by the user**: opening System Info while the Central server was
unreachable/misconfigured showed nothing but "Could not reach the server.
Check the Central server settings." — no hardware info at all, even
though that section is 100% local (`getSystemInfo()`, plain WMI via
PowerShell, no network call whatsoever).

**Root cause**: the original `useEffect` fetched local hardware info and
the server's `getOptions()` via one `Promise.all()`, and treated them as
one all-or-nothing `loading`/`loadError` pair — a `getOptions()` failure
set `loadError` and returned early, discarding the `systemInfo` that had
already arrived successfully in the very same `Promise.all()`. The
full-page early-return (`if (loadError || !systemInfo) return <error
page>`) then hid everything, hardware card included.

**Fixed**: split the two concerns into independent state. `loading`/
`loadError` now cover *only* the local `getSystemInfo()` call (the one
genuinely unrecoverable case — "couldn't even read this machine's serial
number" — still shows the full-page error, since there's nothing to
display without it). A new `serverState` (`'loading' | 'ok' | { 'error',
message }`) covers the server-dependent half — `getOptions()` +
`getAsset()`, via a shared `loadServerData()` helper — and only gates the
owner-assignment section below the hardware card, which is the only part
that actually needs departments/branches/employee list/ownership lookup.
The hardware card itself now renders unconditionally the moment local
info is available, regardless of server reachability.

The existing "Sync latest" button was repointed at the same
`loadServerData()` helper (previously it only called `getAsset()`, not
`getOptions()`) — it now doubles as a "retry connecting" action for the
owner section when the initial load's `serverState` came back `'error'`,
not just a way to refresh an already-successfully-loaded page.

New i18n keys: `assetSync.serverLoading` / `assetSync.serverErrorTitle`
(both locales) for the owner section's own loading/error panels,
distinct from `assetSync.loading` (the local-hardware-info spinner) and
the existing `assetSync.errors.*` messages (reused inside the new
`resolveErrorMessage()` helper, which both the initial load and the sync
button now share instead of duplicating the same three-way
`not_configured`/`server_not_authentic`/generic branching).

**Verified**: `npm run typecheck` and `npm run build` both pass clean.
Same "no GUI display this session" limitation as every other
`AssetSyncPage.tsx` change so far — confirm on a real machine (server
unreachable → hardware card still shows; server back up → "Sync latest"
recovers the owner section without a page reload) before relying on it.

### Real production bug (2026-09-07): employee auto-fill only fired on blur, not on selecting a name

**Reported by the user**: picking an owner name shouldn't require then
separately picking department/branch/phone/Telegram by hand — the whole
point of auto-fill (see the "Employee auto-fill-and-clear" bullet above)
is that selecting a known employee fills in everything else on file for
them, so there's nothing left for a technician to type wrong or
mismatch. In practice this felt like it wasn't happening.

**Root cause**: the auto-fill logic (`handleEmployeeBlur()`, now
`applyEmployeeName()`) was wired to the employee `<input list="...">`'s
`onBlur` only. Clicking a suggestion out of a native `<datalist>`
dropdown sets the input's value (and fires `onChange`) but does **not**
move focus out of the field the way tabbing away or clicking elsewhere
does — so `onBlur` never fired at the moment the name was actually
picked, only later if/when the technician happened to click away.

**Fixed**: the match-and-autofill logic now runs from the input's
`onChange` (every keystroke and every datalist-selection value change),
via a new `applyEmployeeName(name)` that sets `employeeName` and, only
when it exactly matches a known employee, overwrites
Department/Branch/Email/Phone/TelegramChatId in the same state update —
same "always overwrite on match, including clearing an empty field,
never leave a stale value" rule as before, just triggered at the right
moment. `onBlur` is kept pointed at the same function too, as a harmless
no-op safety net for any edge case that sets the value without going
through `onChange`.

**Verified**: `npm run typecheck` and `npm run build` both pass clean.
**Not tested**: the actual datalist-click interaction in a live browser
window (no GUI display this session) — confirm on a real machine that
clicking a suggested name immediately fills Department/Branch/Email/
Phone/Telegram ID with no extra click needed.

### Real production report (2026-09-18): "Could not read this machine's serial number" was a dead end

**Reported by the user**, on an unregistered (never-synced) machine —
System Info sat on "Reading hardware information..." for a while, then
showed nothing but "Could not read this machine's serial number." with
no button of any kind. Asked whether this page pulls from the Central
server at all, since it felt slow, and suggested adding a manual "sync"
button so it wouldn't have to reload everything every time.

**Answering the actual question, confirmed by reading the code**: the
System Info page has **two independent halves**, and only one of them
ever talks to the server (see "Real production bug (2026-08-31): a dead
server connection blanked the whole System Info page" above for the
split's own history):
- **The hardware card is 100% local** — `getAssetSystemInfo()`
  (`assetInfoService.ts`) spawns one `powershell.exe` process running a
  single WMI script (CPU/RAM/disks/GPU/BIOS/network adapters/Windows
  activation status, all in one process so the WMI provider startup
  cost is only paid once — see that file's own comment). This is what
  the slow "Reading hardware information..." step actually is; it never
  reaches the network at all. A 15s timeout on the `execFile()` call is
  the ceiling — on a VM/eval machine, or one where a WMI class query
  hangs (`Get-NetAdapter`, `Get-PhysicalDisk`, the
  `SoftwareLicensingProduct` activation lookup are the likeliest slow
  ones), this can genuinely take that long before failing.
- **A manual "Sync latest" button already exists** — but only for the
  *other* half (departments/branches/employee list + this machine's
  existing-owner record, fetched from the server via `getOptions()`/
  `getAsset()`). It's exactly the button the user asked for; it was
  already built (see "Real production bug (2026-08-31)" above) and
  already answers "does this sync other data too" — yes, the owner/
  antivirus/department fields, on demand, no polling.

**The real bug, found while tracing this**: that "Sync latest" button
only ever renders in the page's *main* return branch, which requires
`systemInfo` to already be set — i.e. the local hardware read must have
already succeeded. On the exact screen the user saw (`loadError` set,
`systemInfo` still `null`), the early-return error branch rendered
`loadError`'s text and **nothing else at all** — no retry button, no
sync button, no way forward short of closing and reopening the whole
app. A machine that fails this local WMI read even once (this specific
case) had no recourse.

**Fixed**: `AssetSyncPage.tsx` gained a `retryCount` state the load
`useEffect` depends on, and the error branch now renders a "ลองใหม่"
(Retry) button that bumps it — re-running the exact same local hardware
read from scratch, no app restart needed. This is deliberately a
**retry** of the local WMI read, not the existing "Sync latest" button
relabeled or reused — the two are different operations (local hardware
re-read vs. a server-side owner/options re-fetch) and conflating them
would have made the retry button's actual effect ambiguous.

**Not fixed, and shouldn't be**: this doesn't make the WMI read itself
faster, or cache it across app restarts — the hardware here (a real
physical machine's disks/GPU/CPU) can genuinely change between runs (a
disk swap, a RAM upgrade), and this page's whole purpose is submitting
*current* hardware state to the server, so silently reusing a stale
cached read would be the wrong fix for a page whose entire job is "tell
the server what's true right now."

**Tested**: `npm run typecheck` and `npm run build` both pass clean.
**Not tested**: the actual retry click in a live browser, or reproducing
the original "no serial number" failure on a real VM/eval machine (no
GUI display and no such machine available this session) — confirm on a
real machine that the retry button re-triggers the WMI read and, on a
machine that genuinely can't read a serial (e.g. a VM with a blank BIOS
serial and no `Win32_ComputerSystemProduct.UUID` either), still fails
cleanly with the same message rather than looping.

### Follow-up (2026-09-18, same day): the retry button didn't fix the user's actual machine — root cause was never "no retry path," and a second bug (SmartCleanAI silent again) pointed at a stale installed build

**Real user follow-up, same session**: (1) the retry button above didn't
help — navigating away from System Info and back (which remounts the
page and re-runs the exact same load effect the retry button also
triggers) still hit the same generic error every time on this specific
machine; (2) SmartCleanAI's "Run anyway" did nothing at all when
clicked — silent, no console window, no error — and the confirm dialog's
own wording in the screenshot read "Downloads and runs Win11Debloat...
This downloads and runs third-party code..." — the **old, pre-fix**
text.

**That second report is the actual key finding.** Grepping the current
source confirmed `en.json`/`th.json`'s `smartClean.subtitle`/`.confirm`
strings already read "Runs Win11Debloat (**bundled with this app**)..."/
"This runs third-party code..." (no "downloads"), and
`windowsSettingService.ts`'s `runSmartClean()` already spawns the
bundled local `Win11Debloat.ps1` via `-File`, not a remote `irm | iex` —
both exactly matching the 2026-09-07 fix documented above, both already
**committed** (`fdc59f9`), not sitting as an uncommitted change. The
screenshot showing the *old* wording therefore isn't a code bug at
all — it means **the app the user actually ran predates that commit**.
This is the single most useful, concrete signal in both of today's
reports: whatever build is currently installed on that machine is
stale, built before at least the 2026-09-07 SmartCleanAI fix (and, most
likely, before the 2026-08-31 System Info hardware/server-state split
and this same day's retry-button fix too, given the timeline) — the fix
for SmartCleanAI here is **rebuild the installer from current source and
reinstall it on that machine**, not a further code change; there is
nothing left in source to fix for that specific symptom.

**For System Info specifically, "even the retry didn't help" is real
information, not a dead end** — it means the local WMI read
(`getAssetSystemInfo()`) is failing *deterministically* on this
hardware, not intermittently, and the previous fix (a retry button) was
only ever a UI-recourse fix for the "no way to retry without restarting
the app" gap — it was never a fix for *why* the read fails, because
until today nothing captured that reason anywhere. That gap is fixed
now: `assetInfoService.ts`'s `getAssetSystemInfo()` (a thin,
diagnostic-discarding wrapper used by `dailyAssetSync.ts`, which has no
UI to show anything anyway) is superseded for user-facing callers by a
new `getAssetSystemInfoDiagnostic()`, which always returns *why* instead
of a bare `null`:
- `powershell.exe` itself erroring or being killed by the 15s timeout —
  the `error.message` (and a stderr excerpt, if any) is included.
- It ran and exited 0, but stdout wasn't valid JSON — a stdout excerpt is
  included (catches a stray warning/banner printed before the real JSON,
  which would otherwise silently break `JSON.parse` with no clue why).
- It ran fine and returned real JSON, but `SerialNumber` came back
  empty — a distinct, plain-language explanation ("this machine's BIOS
  serial number and hardware UUID are both empty/blank — common on some
  VMs or bare-motherboard builds") instead of collapsing into the exact
  same generic message as an outright script failure.
`AssetSyncPage.tsx`'s error screen now shows this as a small "รายละเอียด
ทางเทคนิค:" (technical detail) line under the existing generic message —
still keeps the retry button (a genuinely flaky WMI hang is still a real
possibility worth retrying), but a *deterministic* failure will now show
the same detail on every retry, which is itself the confirmation that
it's not transient. `AssetSystemInfoDiagnostic` was added to
`@shared/assetSync.ts` and threaded through the
`assetSync:get-system-info` IPC channel/preload — `dailyAssetSync.ts`'s
own call site is untouched (still calls the old `getAssetSystemInfo()`
wrapper, which just discards the detail, since that background task has
no UI to show it in anyway).

**Practical next step for this specific machine, once rebuilt**: reopen
System Info and read the new detail line. If it names a genuinely empty
serial+UUID, that's real, unfixable-in-software hardware (a VM template,
or a motherboard with no serial burned in) — there's no software fix for
that, only manually typing a placeholder serial isn't supported by
design (see `assetInfoService.ts`'s own comment: `SerialNumber` is never
fabricated). If it instead names a `powershell.exe` error/timeout, that
points at something environment-specific (a locked-down WMI namespace, a
corrupted WMI repository, group policy) worth investigating on that one
machine directly — not something this session could diagnose further
without access to it.

**Tested**: `npm run typecheck` and `npm run build` both pass clean.
**Not tested**: the actual detail line rendering against a real
`powershell.exe` failure (no such machine available this session) —
confirm on the real reporting machine, once rebuilt, that the detail
line actually shows and names something actionable.

### A blank Serial Number used to blank the whole hardware card (2026-09-18, same day)

**Real user report**: "if a field is empty, put a `-` mark, but other
fields that aren't empty should show normally, not not show at all."
Confirmed by reading `AssetSyncPage.tsx`'s load effect: `if (!info ||
!info.SerialNumber)` treated an empty `SerialNumber` exactly like a
total WMI-read failure — even if `info` came back with every other
field populated (CPU, RAM, brand/model, etc. all read fine), the whole
hardware card was discarded and the full-page error shown instead. Only
a genuinely null `info` (the script itself errored, or its output wasn't
valid JSON) is a real dead end with nothing to display; a present `info`
with just an empty serial still has everything else worth showing.

**Fixed**: the gate is now `if (!info)` only. `systemInfo` is set (and
the hardware card renders normally — each individual empty field already
falls back to "-" via `InfoRow`'s own `value || '-'`, unchanged) whenever
`info` exists at all, regardless of whether `SerialNumber` is present.
A new `systemInfo && !systemInfo.SerialNumber` check replaces the
owner-section (`serverState`-driven loading/error/locked/form) with a
dedicated notice instead — registration genuinely can't proceed without
a serial (there is nothing to identify this machine by), so `canSubmit`
now also requires `systemInfo?.SerialNumber` — but the notice only
replaces the *owner* section, not the hardware card above it, and shows
the same diagnostic detail line `getAssetSystemInfoDiagnostic()` already
returns for exactly this case ("BIOS serial + UUID both empty/blank"),
plus its own retry button (bumps the same `retryCount` the full-failure
error screen's retry button already uses).

**Tested**: `npm run typecheck` and `npm run build` both pass clean.
**Not tested**: the actual rendering in a live browser (no GUI display
this session) — confirm on a real machine with a genuinely blank
serial+UUID that the hardware card now shows every other real field
normally, with only "Serial number" itself reading "-", and that the
owner-section notice (not a full-page blank) explains why registration
is disabled.

### Manual serial entry — a real escape valve for genuinely blank hardware (2026-09-18, same day)

**Real user follow-up, same session**: "fix it so there's SOME way to
identify the owner regardless — some old machines just don't report it,
but there still has to be something that can identify the machine."
Confirmed this is a real, non-hypothetical gap for this org, not an edge
case worth leaving as a hard dead end.

**Added, inside the exact notice block the previous fix above just
introduced**: a text input + "ใช้หมายเลขนี้" (Use this number) button, for
when even a retry can't get WMI to read a serial. `handleConfirmManualSerial()`
folds the typed value straight into `systemInfo.SerialNumber` itself
(`setSystemInfo({...systemInfo, SerialNumber: value})`) rather than
threading a second, parallel "effective serial" value through
`canSubmit`/`handleSubmit`/`handleSync`/the hardware card's own Serial
Number row — once folded in, every one of those already works
correctly with zero further change, since as far as they're concerned a
real serial simply arrived (a little late). `isManualSerial` only exists
to append a small "(กรอกเอง)"/"(manual)" note to that one displayed row
afterward, so it stays clear later this value didn't come from the
hardware itself. Confirming also immediately triggers the normal
`loadServerData()` call (owner lookup, department/branch/employee list)
with the now-non-empty serial, so the page falls straight through to the
ordinary owner section instead of staying on the notice.

**Deliberately a human decision, not this app fabricating a value on
its own** — `assetInfoService.ts`'s own existing comment already
explains why `getAssetSystemInfoDiagnostic()` never invents a
`SerialNumber`: there's no way for *software* to guess a value that's
guaranteed unique across the fleet. A *technician*, on the other hand,
can look at the physical machine and choose something that actually is
unique (a printed asset-tag sticker already on the case, an org-assigned
inventory number, etc.) — the hint text next to the input says exactly
this, and warns explicitly that whatever's typed must not collide with
another machine's value. `Asset.serial_number` has no DB-uniqueness
constraint (confirmed via `models.py` — it's `index=True` only), so a
collision wouldn't crash anything, but it would make `_get_asset()`/
`_submit()` treat the two physical machines as the same asset server-side
— a real, if survivable, mistake this hint exists to head off, not
something the app can validate for uniqueness itself (it has no visibility
into what other machines' serials are).

**Both this and the previous fix's state reset on retry** — `manualSerialInput`/
`isManualSerial` are cleared alongside `loadError`/`missingSerialDetail`
at the top of the load effect, so a `retryCount` bump (the notice's own
retry button) always starts from a clean slate if the auto-read
genuinely succeeds this time.

**Tested**: `npm run typecheck` and `npm run build` both pass clean.
**Not tested**: the actual manual-entry flow in a live browser (no GUI
display this session) — confirm on a real machine with a genuinely
blank serial that typing a value and confirming actually reaches the
owner section, that the hardware card's Serial Number row then shows
the typed value with the "(manual)" note, and that submitting actually
registers the asset under that value.

### SmartCleanAI required admin but never actually asked for it (2026-09-18, same day)

**Real user follow-up, same session, after rebuilding with the
2026-09-07 bundled-script fix**: "is admin required? SmartCleanAI still
does nothing when clicked." Confirmed directly by running the bundled
`Win11Debloat.ps1` for real, unelevated: it prints "Win11Debloat must be
run as Administrator." and then blocks on an interactive `Read-Host
"Restart as Administrator? (y/n)"` — the script has always required
admin and has always tried to self-elevate this way, unmodified from
upstream.

**Root cause, confirmed by grep, not guessed**: the old PowerShell
collector's Windows Config dialog deliberately never added `-Verb RunAs`
to this item's own `Start-Process` call — see "Things to NOT do" and
"Windows Config dialog", item 10 — because that whole dialog's item 10
button was only ever *enabled* once the dialog itself was already
running elevated, so the spawned child already inherited that elevation
for free. **That precondition doesn't exist in the redesigned Electron
"Windows Setting" tab at all** — confirmed via grep: `WindowsSettingTab.tsx`
has zero elevation checks anywhere (by design, see its own top-of-file
comment — 7 of the 10 items are plain deep-links that need no elevation
handling in this app). This app itself is normally **not** run elevated,
so `runSmartClean()`'s spawned `powershell.exe -File ...` was never more
elevated than the app itself — every click fell through to the script's
own interactive Y/N self-elevation prompt, sitting inside a console
window that's easy to miss or not recognize as needing a keypress, which
is exactly what read as "nothing happened."

**Fixed**: `runSmartClean()` now requests elevation itself, up front, via
a hidden intermediary `powershell.exe -WindowStyle Hidden -Command
"Start-Process powershell -Verb RunAs -ArgumentList ..."` — Node's
`spawn()` has no native equivalent to the Win32 "runas" `ShellExecute`
verb, only `Start-Process -Verb RunAs` does, so a one-line PowerShell
shim is the standard way to request it from a non-shell process. The
first thing the user now sees after clicking "Run anyway" is a normal
Windows UAC consent prompt — declining it is a silent no-op (same as
declining UAC anywhere else in Windows), accepting it launches the real
script in its own new elevated console exactly as before. The script
itself is untouched (still vendored verbatim, still has its own
`Read-Host` self-elevation path) — its own check now simply always
passes, since the process it's running in is already elevated by the
time it starts.

**Follow-up, same day: the first fix attempt above still didn't work —
found and fixed the actual real bug.** The user reported the exact same
symptom on the real, freshly-installed v5.6 build: clicking "Run
anyway" produced no UAC prompt at all, nothing visible. This session's
own tool shell turned out to share the same interactive desktop session
(Session 1, the real active console session — confirmed directly via
`query session` + `[Diagnostics.Process]::GetCurrentProcess().SessionId`,
both showing `1`, and `Get-Process` finding the real running "Endpoint
Smart Guard" processes in that same session), so this was reproducible
and debuggable for real, not blocked by "no desktop" as first assumed.

Isolated via a controlled marker-file test (an elevated command that
writes a file, so success/failure can be checked without relying on
seeing a window): running `Start-Process powershell -Verb RunAs
-ArgumentList ...` directly from an interactive PowerShell session
worked every time. Running the **exact same command**, nested inside a
hidden shim spawned via Node's `child_process.spawn()` — the actual
code path `runSmartClean()` uses — silently failed every time: the
outer shim exited cleanly (code 0, no thrown error), but the elevated
grandchild it was supposed to launch never appeared. Narrowed to the
exact cause by testing 5 variants that independently toggled `detached`
and `windowsHide`: **`detached: true` on the shim is what breaks its own
nested `Start-Process -Verb RunAs` call** — every `detached: true`
variant failed (marker file never written), every `detached: false`
variant succeeded (marker file written correctly), and `windowsHide`
made no difference in either direction. This machine's UAC is also
configured to elevate without prompting (`ConsentPromptBehaviorAdmin =
0`, confirmed via the registry) — which is why no visible consent
dialog was ever expected here either way, but that setting is unrelated
to the actual bug; the same `detached: true` breakage would silently
swallow the elevation on a machine with a normal prompting UAC config
too, just manifesting as "no UAC prompt at all" there instead.

**Fixed for real**: removed `detached: true` from the shim's `spawn()`
call (`child.unref()` removed alongside it, since it only matters
for a detached child). The shim doesn't need to survive independently
of this app's own lifetime — it only ever runs `Start-Process` and
returns; the actual elevated process it launches via `-Verb RunAs` is
already its own separate process tree regardless of whether the shim
that requested it was detached.

**Tested**: `npm run typecheck` and `npm run build` both pass clean.
The fix's mechanism was verified directly and rigorously on this real
machine (not guessed) — a marker-file write succeeded through the exact
nested elevation pattern once `detached: true` was removed, and a
`Start-Process -Verb RunAs`-elevated Notepad launched successfully as
an independent sanity check of the underlying elevation mechanism
itself. The real bundled `Win11Debloat.ps1` path was also run through
the corrected spawn call directly (not just the marker-file toy case) —
a new `conhost.exe` appeared at the matching timestamp, consistent with
its console launching, though its own window/command-line details
couldn't be read from a non-elevated query (a separate, expected
cross-integrity-level visibility restriction, not itself a failure
signal) — deliberately did not interact with its live interactive menu
further, to avoid accidentally triggering a real system change on this
dev machine. Confirm on the actual reporting machine that clicking "Run
anyway" now genuinely opens Win11Debloat's console.

### SmartCleanAI's console flashed and closed immediately, even with elevation now working (2026-09-18, same day)

**Real user follow-up, same session, after the v5.7 `detached` fix
above**: "it runs through now [the UAC prompt appears and is accepted],
but a console window opens and disappears right away — no program at
all." Genuine progress from the previous report (elevation itself now
works), but a new, different failure right after.

**Root cause, found in the vendored script itself, not guessed**:
`Win11Debloat.ps1` has its own explicit guard, right after its
`param()` block:
```powershell
if ($PSVersionTable.PSEdition -eq 'Core') {
    Write-Host "Win11Debloat requires Windows PowerShell 5.1, but it is running under PowerShell $($PSVersionTable.PSVersion) (pwsh / Core edition)." -ForegroundColor Red
    ...
    exit 1
}
```
It refuses to run under PowerShell 7 (`pwsh`/Core) at all — it depends
on Windows-PowerShell-5.1-only modules (`Appx`'s `Get-AppxPackage`/
`Remove-AppxPackage`, and `Get-ComputerRestorePoint`) that don't load
under Core. Hitting this `exit 1` with no `-NoExit` on the console is
exactly "opens and closes immediately, nothing visible long enough to
read." `runSmartClean()`'s `Start-Process powershell -Verb RunAs`
launched the elevated target via the **bare name** `powershell` —
normally resolves to real Windows PowerShell via the `App Paths`
registry key regardless of whether PowerShell 7 is also installed
(`pwsh.exe` is a different filename, doesn't register itself as
`powershell`), and reproducing this directly on this session's own dev
machine (confirmed via `Get-Command powershell`: resolves correctly to
`C:\WINDOWS\System32\WindowsPowerShell\v1.0\powershell.exe`, and `pwsh`
isn't even installed here) could **not** reproduce the Core-edition
exit — but relying on bare-name PATH resolution at all is one more
thing that can differ machine to machine (a different PATH order, a
shim, a `doskey` alias, an App Execution Alias) for no real reason, when
the actual requirement is unambiguous: always the genuine v1.0 Windows
PowerShell, never whatever `powershell` happens to resolve to on a given
machine. A modern IT workstation plausibly having PowerShell 7 installed
alongside Windows PowerShell (common — many tools bundle/install it)
made this a real, not just theoretical, risk.

**Fixed**: added `WINDOWS_POWERSHELL_EXE` — a constant built from
`process.env.SystemRoot`/`WINDIR` joined to the fixed relative path
`System32\WindowsPowerShell\v1.0\powershell.exe` — and pinned **both**
the outer elevation shim's own `spawn()` target and the `Start-Process`
call's elevated target to this exact path, instead of the bare name
`powershell`/`powershell.exe` either place. This removes the ambiguity
entirely regardless of what else is installed or how PATH is
configured on any given machine — the script's own guard becomes
unreachable, since it will now always genuinely be Windows PowerShell
5.1 (Desktop edition) that runs it.

**Tested**: `npm run typecheck` and `npm run build` both pass clean.
Deliberately did **not** re-run the real elevation flow again this
attempt, to avoid leaving yet another orphaned elevated Win11Debloat
console idling on this real, shared dev machine (a couple already sit
open from the previous fix's own verification, sitting idle at the
tool's own interactive menu, never given any input — harmless, but
Task Manager-visible; close them by hand if this machine is ever used
for something else). The change itself is a small, low-risk,
standard "pin to a known-good full path instead of PATH-resolving a
bare name" pattern — confirm on the actual reporting machine (which is
what would have PowerShell 7 installed, if that's genuinely the cause
here) that Win11Debloat's console now stays open and shows its real
menu.

### Tray "Quit" now stays quit until manually reopened (2026-09-18, same day)

**Real user request, same session**: right-clicking the tray icon →
"Quit \<display name\>" (the password-gated full-exit action, distinct
from a plain window close, which only hides to tray — see
`performCloseToTray()`) should leave the app closed **permanently**,
not have it silently come back at the next Windows login — only a
deliberate manual reopen (double-clicking the shortcut/icon again)
should bring it back.

**Root cause this was actually missing**: `app.whenReady()` calls
`app.setLoginItemSettings({ openAtLogin: true, ... })` **unconditionally
on every real launch** (see "Daily auto-sync" → "auto-start at Windows
login" above) — by design, so the app is always running by the next
reboot without anyone needing to remember to reopen it. That's correct
for every ordinary case (a plain window close, a crash, a Task Manager
kill) but was never meant to survive an admin *deliberately* choosing
to quit via the password-gated tray action — before this fix, quitting
that way still left the Windows Startup registration in place, so the
app would just relaunch itself at the very next login regardless of
that explicit choice.

**Fixed**: new `disableAutoLaunchOnQuit()` helper (`main/index.ts`) —
calls `app.setLoginItemSettings({ openAtLogin: false })` — invoked from
**both** of `requestQuit()`'s two real-quit paths: the no-password-set
fail-open branch, and the `lock:confirm-exit` IPC handler (after the
admin password is actually verified). **Deliberately not called from
`performCloseToTray()`, or from the generic `app.on('before-quit', ...)`
cleanup handler** (which fires for *every* quit reason, including these
two, since they call `app.quit()`) — only these two specific,
deliberate, password-confirmed "Quit" actions should disable the login
item; a plain minimize-to-tray, a crash, or an OS shutdown were never a
decision to stop auto-starting and must not be treated as one.
`whenReady()`'s own unconditional `setLoginItemSettings({ openAtLogin:
true, ... })` call re-registers it the next time the app genuinely
starts again (a manual double-click) — no extra step needed to restore
normal auto-start-at-login behavior once reopened.

**Tested**: `npm run typecheck` passes clean. **Not tested**: the
actual end-to-end behavior on a real machine (quit via tray → reboot/
re-login → confirm the app does NOT auto-launch → manually reopen it →
confirm it now shows up in Windows' Startup Apps list again) — no
real reboot cycle available this session; confirm on a real machine.

### System Info's local WMI read timeout raised 15s → 15 minutes, with a manual-entry fallback on total failure too (2026-09-18, same day)

**Real user report, with the new diagnostic detail line actually doing
its job**: "Technical detail: powershell.exe did not finish within 15s
(killed/timed out)" — the exact message `getAssetSystemInfoDiagnostic()`
now surfaces (see the earlier section this session), on a real, slower/
older machine. Investigated directly on this session's own dev machine
first: ran every individual WMI call `getAssetSystemInfo()` makes
(`Win32_OperatingSystem`, `Win32_BIOS`, `Win32_Processor`,
`Get-PhysicalDisk`, `Win32_ComputerSystem`/`Product`, `Win32_BaseBoard`,
`Win32_VideoController`, `SoftwareLicensingProduct`,
`Win32_PhysicalMemory`/`Array`, `Get-NetAdapter`) individually via
timed background jobs, and the exact combined script end to end — every
single one completed in a few seconds at most, nowhere near 15s. This
machine genuinely isn't the slow one; the real report is from a
different, actually-old machine this session has no access to, so the
specific slow WMI class on *that* machine couldn't be identified
directly — meaning any specific timeout number chosen here is a guess,
not a measured value.

**Went through several rounds with the user in real time, settling on a
combined fix rather than one specific number**:
1. First raised `timeout` on the `execFile()` call from 15s to 30s.
2. The user clarified this page must not give up early at all if it can
   be helped — the whole point of this read is registering the
   machine's owner, so waiting longer is strictly better than failing
   fast when the read would have succeeded given more time. Raised to
   60s.
3. Asked directly whether 60s was actually enough — honestly answered
   no, since the real reporting machine's own true completion time is
   unknown (it was killed at the old 15s ceiling before it could
   finish, so there's no way to know if it needed 16s or 200s).
4. Settled on 30 minutes (`ASSET_INFO_TIMEOUT_MS`, a named constant
   referenced by both the `execFile()` call and the timeout message
   text so they can't drift out of sync) **plus** a real fallback path
   for once even that's exceeded — see below — rather than continuing
   to guess a single number that might just repeat the same report at a
   new ceiling.
5. Immediate same-day follow-up: 30 minutes was judged too long a wait
   before the manual-entry fallback actually kicks in — brought back
   down to **15 minutes**. The fallback path (below) is what actually
   does the load-bearing work here regardless of the exact number, so
   shortening the ceiling only ever means reaching that fallback sooner
   on a machine that's going to hit it anyway.

**The fallback, the actual point of the final design**: on a total read
failure (exec error/timeout, or unparseable output), `getAssetSystemInfoDiagnostic()`
now resolves a **blank-but-usable fallback `AssetSystemInfo`** (a new
`fallbackInfoOnReadFailure()` — `PCName`/`CurrentUser` filled in via the
already-existing, previously-unused `getFallbackPcName()`/
`getFallbackCurrentUser()` helpers, which read `os.hostname()`/
`os.userInfo()` directly with no WMI round-trip at all; every other
field blank) instead of a bare `info: null`. This is what actually lets
`AssetSyncPage.tsx`'s existing missing-serial notice — manual serial
entry included, see "Manual serial entry — a real escape valve for
genuinely blank hardware" above — take over on a **total** failure too,
exactly like it already did for "WMI ran fine but the serial itself is
blank." No renderer changes were needed at all: `AssetSyncPage.tsx`'s
`if (!info.SerialNumber)` branch already existed and already does the
right thing the moment `info` stops being `null`. The page's own
`if (!info)` full-page-error branch is kept as a defensive fallback
(never trust that main always behaves exactly as documented) but should
never actually trigger in practice now.

**A related, smaller real gap found in the same investigation**: the
page's own `loading` screen — shown for the whole duration of this now-
much-longer possible wait — was a single static text line with **no
spinner or any other animation at all**, exactly the kind of screen a
user watching a long wait would reasonably read as frozen. Added the
same `<RefreshCw className="animate-spin" />` icon this page already
uses in its `serverLoading`/`syncing` states.

**Tested**: `npm run typecheck` and `npm run build` both pass clean.
**Not tested**: the actual end-to-end fallback flow on a real machine
whose WMI read genuinely fails (no such machine available this
session) — confirm that after 15 minutes (or immediately via a
simulated failure), the missing-serial notice with manual entry
actually appears instead of a dead-end error, and that a manually
typed serial then flows through to a successful registration exactly
like the "blank serial" case already does.

### Not yet built (beyond Phase 2)

- **Decided (2026-08-29, once Phase 2 shipped): the standalone collector
  is dropped from the bundled installer** — see "Endpoint Control" Phase
  5's "Collector dropped from the bundle" for what actually changed.
  `ITAssetSync.ps1`/`ITAssetSync.exe` themselves are untouched and still
  buildable/distributable standalone (`client\build.ps1`) for an org that
  wants only the collector with no interest in Endpoint Control — this
  was specifically about the *combined* installer no longer installing
  both as separate programs with separate icons.
- **A real click-through test of `AssetSyncPage.tsx`** on a machine with
  a display — see "Not tested" above.
- **A real click-through test of the new "Windows Setting" tab** — see
  Phase 2's own "Tested"/"Not tested" note above.
- **Deciding what happens to the local-lock-screen vs. this new page's
  relationship long-term** — e.g. should submitting asset data require
  the app to be unlocked (it does today, implicitly, since the whole app
  is gated behind `LockScreen`), or could an unattended/kiosk-style
  first-run flow ever be wanted. Not raised as a problem yet, just an
  open question nobody has asked for a change on.

### Phase 2 design — Windows Config, redesigned as deep-links (implemented, see the checkpoint above)

**Confirmed with the user, session after Phase 1 shipped — this was the
design, implemented as-is in a later session (see the checkpoint
above).** The starting question was "can this collapse to one page" — the answer
turned out to be yes, and much more simply than a literal 1:1 port of
the old 800-line PowerShell dialog would suggest, because most of that
dialog's complexity (2 tabs, `dialogLock`/`batchState`, factory-function
closures, async Runspace jobs, restart tracking) existed to make
*this app* safely perform registry/WMI writes on the user's behalf. The
new design mostly stops doing that: **for 7 of the 10 items, the button's
entire job is to open the relevant native Windows Settings/Control Panel
page and let the admin make the change through Windows' own UI** — no
registry write, no elevation handling, no restart-prompt tracking, and
no "needs admin" label, all owned by this app, needed at all for those
items, because Windows' own Settings app already handles its own
UAC prompts and its own "this needs a restart" messaging natively.

**One flat page, no tabs.** The old "Need Restart" / "Non Restart" 2-tab
split (see "UI redesign (collector .exe)" → "2-Tab Windows Config
Dialog") existed only because ticking a restart-needing item together
with a non-restart item risked losing track of pending state across a
shared batch. That risk doesn't exist anymore: every item below is its
own independent, immediately-actionable button — there is no shared
"Apply" batch at all, so there's nothing to track across tabs. Every
"ต้องรีสตาร์ทเครื่อง" / "ไม่ต้องรีสตาร์ทเครื่อง" label and every "[ต้อง Admin]"
suffix is dropped from the UI text for the same reason: this app isn't
the one making the change or triggering the restart anymore, so it has
nothing accurate left to say about either.

**Per-item design:**

| # | Item | New mechanism | Notes / confidence |
|---|---|---|---|
| 1 | เปลี่ยนชื่อเครื่อง (Rename) | Open `ms-settings:about` (Settings → System → About, has "Rename this PC") | High confidence — well-established URI |
| 2 | Delivery Optimization | Open `ms-settings:delivery-optimization` | High confidence — well-established URI |
| 3 | System Locale | Open the legacy `intl.cpl` applet (Region dialog) | High confidence the applet itself is right, but it lands on the **Region** dialog, not directly on "Change system locale" — the admin still clicks the "Administrative" tab → "Change system locale" button themselves once there (no known direct URI to that specific sub-dialog on modern Windows). Still a real simplification over the old registry-writing approach. |
| 4 | Display Language | Open `ms-settings:regionlanguage` — **confirmed: the two "set as display language" (ไทย/อังกฤษ) radio buttons are dropped entirely, not carried over** | **Already precedented in this exact codebase** — `ITAssetSync.ps1`'s current "Add a language" button already does exactly this (see "Item 4 (Display Language): auto-install replaced by an 'Add a language' button"). `ms-settings:regionlanguage` already exposes the same "set as display language" toggle directly in Windows' own UI, so this item becomes a single deep-link button with no extra controls next to it — the `rbDispSetTh`/`rbDispSetEn` radios and their `Set-WinUILanguageOverride` call are not ported. |
| 5 | Input Hotkey (สลับภาษา) | Open `ms-settings:typing-advanced` (Settings → Time & language → Typing → Advanced keyboard settings) | **Empirically verified on the real target Windows 11 machine, both directions.** `rundll32.exe shell32.dll,Control_RunDLL input.dll` (the classic Windows 7–10 route) was tested for real and **confirmed broken** on this Windows 11 build — the process launches but no window ever appears (Microsoft has quietly dropped this legacy entry point). `ms-settings:typing-advanced` was tested and confirmed to open exactly the right page (screenshot-verified). From there the admin clicks the page's own "Input language hot keys" link once to reach the classic "Text Services and Input Languages" dialog's "Advanced Key Settings" tab — the same one-extra-click shape as item 3 (System Locale), not a new exception. No direct URI reaches that classic dialog on its own; this is the certain path. |
| 6 | Time Zone | Open `ms-settings:dateandtime` | High confidence — well-established URI |
| 7 | รหัสผ่านบัญชี Windows (local account) | Launch `netplwiz.exe` (equivalently `control.exe userpasswords2`) | High confidence, still present in current Windows 11. Matches the *original* feature's own requirement better than `ms-settings:signinoptions` would (that URI only ever manages the *currently logged-in* account's own password) — `netplwiz` shows every local account and lets the admin pick one and click "Reset Password", same "target any account, not just whoever's logged in" behavior this feature always needed (see "Item 7's account combo" under "Windows Config dialog"). Windows itself prompts for elevation via UAC if/when needed — this app never needs to check `Test-IsElevated` for this button at all. |
| 8 | อัปเดตโปรแกรมทั้งหมด (winget) | **Keep as a real feature**, reimplemented in Node | No Windows Settings page does this, so this is the one item (besides #10) that still needs this app to actually run something: `winget upgrade --all --include-unknown --silent --accept-package-agreements --accept-source-agreements` via `child_process.spawn`, streaming stdout/stderr into a log panel. Much simpler to get right in Node than the original PowerShell version was — Node's `spawn()` gives async, non-blocking stdout/stderr streams natively, so none of the original's hard-won lessons (never invoke a scriptblock on a raw Thread, two independent reader Runspaces to avoid a pipe-buffer deadlock, `Register-ObjectEvent`'s batching problem) apply at all; those were all PowerShell/WinForms-message-pump-specific problems. `--include-unknown` must be kept for the same reason as before (without it winget silently skips packages whose installed version it can't determine). |
| 9 | เปิด/ปิด Windows Update | **Dropped entirely** | Explicit user decision — not ported, not kept as a stub. All four enforcement layers this item used to write (AU policy registry, `wuauserv` service, scheduled tasks, `SetDisableUXWUAccess`) go away with it. |
| 10 | SmartCleanAI | **Keep as a real feature**, reimplemented in Node | Same command as today, just launched from Node instead of PowerShell: spawn a new visible console running `powershell -NoExit -Command "& ([scriptblock]::Create((irm 'https://debloat.raphi.re/')))"`. **The pre-run confirmation dialog must be kept** even though the "needs admin" *label* is being removed elsewhere — those are two different concerns: this item downloads and runs unpinned third-party code with (likely elevated) system access, and that risk doesn't go away just because this app stopped displaying an admin-required badge for the *other* 9 items. Don't drop the confirm on the theory that "we're removing admin language everywhere now." |

**Electron mechanics for items 1–7** (all "open X", no admin/elevation
code in this app at all):
- `ms-settings:...` URIs — open via Electron's `shell.openExternal()`,
  which resolves a `ms-settings:` URI through Windows' own URI-handler
  registration, same as a browser link.
- `intl.cpl` / `netplwiz.exe` — these are not URLs, so
  `shell.openExternal()` doesn't apply; use
  `child_process.execFile('control.exe', ['intl.cpl'])` and
  `child_process.execFile('netplwiz.exe', [])` (both resolve via PATH on
  every Windows install) instead.

**Net effect on complexity**: the ~800-line `Show-SystemSettingsDialog`
(2 tabs, `dialogLock`/`batchState`, `New-Tab1Continuation`/
`New-Tab2Continuation` factory functions, `Start-DOModeJob`/
`Start-WingetJob`, restart/logout prompts) collapses to one flat list of
9 buttons (items 1–8, 10 — #9 dropped), where 7 of them are a
one-line `shell.openExternal()`/`execFile()` call each, and only 2
(winget, SmartCleanAI) need the kind of "confirm → spawn → stream
output" logic the old dialog needed for *every* item. No shared Apply
button, no restart tracking, no elevation checks anywhere in this app.

**Placement — confirmed, nothing left open in this design:** Windows
Config does not get a sidebar page of its own. It's a new tab inside the
existing Settings page, labeled **"Windows Setting"** (English term,
used verbatim in both `en.json`/`th.json`) — see the "Naming note" at
the top of this whole section for why an earlier draft of this document
said "System Info" here instead (that name got claimed by the renamed
Phase 1 page before this placement question was settled). Current
sidebar order (for reference, unaffected by this Phase 2 work):
`Dashboard → System Info → App & Web Tracking → Process Control → USB
Control → Logs → Settings`.

### Three Phase 2 deep-link items replaced with direct classic-applet launches, plus a real `launchDetached()` elevation bug fixed (2026-10-07)

**Real on-machine re-verification, prompted by the user asking to re-test
item 5 (Input Hotkey) and re-check items 1/6 (Rename/Time Zone) for the
same "lands on the general page, one extra click away" gap** — using the
exact same EnumWindows-before/after-diff methodology this file's own
Phase 2 design table was originally built from (not trusted from memory):

- **Item 5 (Input Hotkey)**: `ms-settings:typing` (the then-current fix,
  see "Don't use `ms-settings:typing-advanced`..." under "Things to NOT
  do") still lands on the general Typing page, one "Advanced keyboard
  settings" click away from the real control. Tested
  `control.exe input.dll,,{C07337D3-DB2C-4D0B-9A93-B722A6C106E2}{HOTKEYS}`
  (the classic CLSID-addressed Control Panel applet, same `{GUID}{HOTKEYS}`
  CLSID the old `rundll32 shell32.dll,Control_RunDLL input.dll,,...` route
  already used — see "PowerShell quirks") — confirmed via EnumWindows
  diff to open "Text Services and Input Languages" **directly**, no extra
  click. The `rundll32`-fronted version of the same CLSID was re-tested
  too and confirmed still broken (no window appears) — `control.exe`
  itself is the part that matters, not the CLSID.
- **Item 1 (Rename)**: `ms-settings:about` lands on the general About
  page, "Rename this PC" further down. `SystemPropertiesComputerName.exe`
  (no arguments) confirmed via the same diff to open System Properties
  **directly** on the Computer Name tab, "Change..." button right there.
- **Item 6 (Time Zone)**: `ms-settings:dateandtime` lands on the general
  Date & time page. `control.exe timedate.cpl` confirmed via the same
  diff to open the classic Date and Time dialog **directly**, "Change
  time zone..." right on its first tab.
- **Items 2/4 (Delivery Optimization, Display Language) are unchanged** —
  re-confirmed no classic Control Panel applet exists for either (both
  are Windows 10/11-era Settings-only features), so both still go through
  `shell.openExternal()`. `WindowsSettingDeepLink` (`shared/windowsSetting.ts`)
  narrowed from 5 members to just these 2; `DEEP_LINK_URIS` in
  `windowsSettingService.ts` dropped the other 3 entries. Three new
  dedicated methods — `openInputHotkeys()`, `openRenamePc()`,
  `openTimeZone()` — were added to `WindowsSettingApi`/the service/
  preload/`main/index.ts`'s IPC handlers instead, mirroring the existing
  `openSystemLocale()`/`openLocalAccountPassword()` shape (non-ms-settings
  classic-applet launches already had their own dedicated methods, not
  `openDeepLink()`). `WindowsSettingTab.tsx`'s `DEEP_LINK_ITEMS` for
  `rename`/`inputHotkey`/`timeZone` now call these new methods instead of
  `openDeepLink('rename'|'input-hotkey'|'time-zone')`; both locale files'
  descriptions for these three items were rewritten to say "opens X
  directly" instead of "click Y there" (there's no second click anymore).

**A real, separate bug was found and fixed while re-testing, not by
inspection alone**: `launchDetached()` (used by every non-ms-settings
item: `openSystemLocale`/`openLocalAccountPassword`/the three new
methods) built on `execFile()` + a non-zero-exit-code-means-error
callback — but `control.exe`/`netplwiz.exe`/`SystemPropertiesComputerName.exe`
routinely exit non-zero even after opening a real window successfully
(confirmed directly: both plain Node `execFile` and `spawn()` reproduced
this against `intl.cpl`, already in production use, not just the new
targets), so **every click through this path was reporting a false
"ไม่สามารถเปิดได้" error** regardless of whether the tool actually opened.
First fix attempt switched to `spawn()` + `'spawn'`/`'error'` events
instead of the exit code (a GUI tool's own exit code has no meaning to
whoever launched it) — this is correct and necessary, but **testing it
for real surfaced a second, more serious bug underneath**: `spawn()`
reported `ok:false` with `spawn SystemPropertiesComputerName.exe EACCES`
and the identical error for `netplwiz.exe`, on every attempt, on this
real dev machine. Chased down to the actual Win32 error via .NET's
`[System.Diagnostics.Process]::Start()` with `UseShellExecute=$false`
(the same `CreateProcess` path `spawn()`/`execFile()` use) against both
targets directly — both threw **Win32 error 740,
`ERROR_ELEVATION_REQUIRED`**, not a generic permissions problem.
`SystemPropertiesComputerName.exe` and `netplwiz.exe` **both carry a
manifest that requires administrator privileges merely to start**, not
just to make a change inside them — confirmed this isn't new to the
`openRenamePc()` addition, `netplwiz.exe` via `openLocalAccountPassword()`
had silently had this exact same bug since that method was first added
(it has always used `execFile()`/plain `CreateProcess`, which categorically
cannot honor an elevation-required manifest at all, regardless of exit-code
vs. event-based error detection — fixing the exit-code bug alone would
still have left this path broken, just with a different, equally-wrong
error).

**The actual fix**: `launchDetached()` was replaced with
`launchViaShellExecute()` — a hidden `powershell.exe -WindowStyle Hidden
-Command "Start-Process -FilePath '<path>' -ArgumentList '<arg>'"` shim,
the same mechanism `runSmartClean()` already uses one method below it in
the same file, minus `-Verb RunAs` (deliberately — letting the target's
own manifest decide whether elevation is needed, rather than forcing it
unconditionally the way SmartCleanAI's confirm-gated admin action does).
`Start-Process` performs a real `ShellExecute`, which is what actually
honors a `requireAdministrator` manifest (showing the normal Windows UAC
consent prompt, or silently auto-approving it on a machine whose UAC
policy is configured that way — confirmed directly: `Start-Process`
against both targets from this exact non-elevated shell succeeded where
plain `CreateProcess` failed with 740) — `CreateProcess` (what `spawn()`/
`execFile()` always call, with or without `shell: true`) has no mechanism
to request or honor this at all. Applied uniformly to **every** item that
goes through this helper, including `control.exe` targets that don't need
elevation and already worked fine via plain `CreateProcess` — so a future
admin-only classic applet added to this tab can never silently
reintroduce this same failure. Same `WINDOWS_POWERSHELL_EXE` absolute-path
constant `runSmartClean()` already uses (never the bare `powershell` name
— see that method's own comment for why), and the same "no `detached:
true` on this shim" rule (confirmed by that method's own prior testing
to silently break a nested `Start-Process` call).

**Tested, for real, not just compiled**: `npm run typecheck`/`npm run
build` both pass clean. The actual compiled behavior was verified end to
end on this real machine via the exact EnumWindows-before/after-diff
methodology this whole feature was designed against — not just "the
promise resolved `ok:true`":
- The original `launchDetached()` (`execFile`, exit-code-based) was
  confirmed to report a false error for `intl.cpl` despite a real window
  opening.
- The intermediate `spawn()`+event version was confirmed to correctly
  report `ok:true` for `control.exe` targets (`intl.cpl`/`timedate.cpl`/
  the input-hotkeys CLSID — all three opened real, confirmed-via-diff
  windows) but to report `ok:false` with a real, reproducible `EACCES`
  for `SystemPropertiesComputerName.exe`/`netplwiz.exe` specifically.
- `[System.Diagnostics.Process]::Start(UseShellExecute:$false)` against
  both failing targets directly reproduced the same failure with the
  real Win32 error code exposed: 740 (`ERROR_ELEVATION_REQUIRED`).
- The final `launchViaShellExecute()` design was run against all 5
  targets (`openSystemLocale`/`openTimeZone`/`openInputHotkeys`/
  `openRenamePc`/`openLocalAccountPassword`) in one pass: all 5 reported
  `ok:true`, and an EnumWindows diff confirmed 4 genuinely new windows
  appeared ("Region", "Date and Time", "Text Services and Input
  Languages", "User Accounts"); the 5th (`SystemPropertiesComputerName.exe`
  → "System Properties") reused an already-open instance from an earlier
  manual test in the same session rather than opening a second window —
  confirmed via `Win32_Process.CreationDate` that this is this specific
  classic dialog's own singleton behavior (it activates an existing
  instance instead of spawning a duplicate), not a failure of the new
  launch path — and separately confirmed that instance really was
  running elevated (a non-elevated `Stop-Process`/`taskkill` against it
  was refused with "Access is denied"), which is itself further
  confirmation that a `ShellExecute`-based launch really did trigger (or
  silently auto-approve) the manifest's elevation requirement, exactly as
  intended.
- The `netplwiz.exe` ("User Accounts") and `SystemPropertiesComputerName.exe`
  ("System Properties") windows opened during this verification are both
  still running elevated and were left open on this dev machine (neither
  could be closed from this non-elevated session) — same "harmless
  leftover elevated test window, close by hand later" precedent already
  documented elsewhere in this file for SmartCleanAI testing.
**Not tested**: an actual click-through inside the running Electron app
itself (no GUI display available this session) — the service-level logic
was exercised directly via equivalent standalone Node scripts against the
real compiled command strings, not by clicking the real buttons in a
live window. Confirm on a real machine that each button's click still
feels instant and that a genuine (non-silently-auto-approved) UAC prompt
appears correctly for Rename/Local account password on a normally-
configured machine.

### Device Information moved off Dashboard onto System Info (2026-08-29, later)

Real user feedback: the Dashboard page's "Device Information" card
(`DeviceInfoPanel.tsx`, backed by `systemInfo.getHardwareInfo()` —
serial number, brand/model, OS, CPU, RAM, GPU, storage) was redundant
next to the System Info page's own, more detailed hardware card (backed
by `assetSync.getSystemInfo()` — the near-verbatim port of the old
collector's `Get-SystemInfo`), and the user specifically didn't want two
different hardware summaries on two different pages.

- **`DeviceInfoPanel.tsx` deleted outright**, its usage removed from
  `DashboardPage.tsx`, and its now-unused `deviceInfo.*` i18n keys
  removed from both locale files. **`systemInfo.getHardwareInfo()` and
  its IPC channel are NOT dead code** and must stay — `EndpointBridge`
  still calls it for this machine's serial number (device identity for
  the websocket connection), and `getInstalledPrograms()` (the sibling
  API on the same `SystemInfoApi`) still backs `LogsPage.tsx`'s
  "Installed Programs" tab. Only the Dashboard-page *display* of this
  data was removed, not the underlying service.
- **System Info's own hardware card was missing 3 fields the old
  collector's PC Info panel always showed** — confirmed by grepping
  `ITAssetSync.ps1`'s `Add-WpfReadOnlyRow` calls directly: **Mainboard**,
  **BIOS** (version), and **GPU**. All three were already being *fetched*
  (`AssetSystemInfo.Mainboard`/`.BIOSVersion`/`.GPU`, already submitted
  to the server on save) but never actually *rendered* on this page — a
  real, confirmed gap, not a hypothetical one. Added as three more
  `InfoRow`s (`CircuitBoard`/`Microchip`/`Monitor` icons respectively).
  Conversely, System Info already shows `MacAddress`/`OSBuild`, which the
  old collector's panel never displayed at all — the two field sets were
  never a strict superset of each other in either direction; don't
  assume "port everything from the old collector" is a one-way street.
  `CurrentUser` was deliberately **not** added as a display row — the
  old collector never showed it as a labeled field either, only used it
  internally as a default value candidate (see `ITAssetSync.ps1` line
  ~1584); adding a UI row for it would be new scope, not parity.

### Log retention default changed 30 days → 3 years (2026-08-29, later)

`DEFAULT_RETENTION_SETTINGS` in `shared/monitoring.ts` (the fallback a
fresh install's `settingsStore.ts` uses when no local retention-settings
file exists yet, and `SettingsPage.tsx`'s own initial `useState` before
the real value loads) changed from `{ value: 30, unit: 'days' }` to
`{ value: 3, unit: 'years' }` — explicit user decision. Sizing context
that came up in the same conversation, worth keeping in mind for any
future default-retention discussion: this monitoring data (app-session/
system/process-blocked/file-opened/usb-device events) is stored
**per-machine only**, never centrally aggregated (only pulled on-demand
via Endpoint Control) — a real machine's own "Log storage used" reading
was 109.7 KB across 8 days at the time this was decided, so even a heavy
user's 3-year local footprint should land in the tens-of-MB range per
machine, not a real disk-space concern.

### Non-functional search box removed from Topbar (2026-08-29, later)

`Topbar.tsx`'s "Search devices, users, or logs..." input had no `value`/
`onChange`/state binding at all — a leftover from the original BrokenHart
UI design that was never actually wired up. Typing into it silently did
nothing, which read as a real bug to a user who tried it. Removed
outright (replaced with a plain `flex-1` spacer to keep the other topbar
controls right-aligned as before) rather than left in place or built out
— building real cross-page search (devices/logs/etc.) was explicitly
deferred, not requested. The unused `topbar.search` i18n key was removed
from both locale files too.

### Daily auto-sync (2026-09-07)

**Real user question, traced back to a real gap**: the Dashboard's
"ไม่อัปเดตข้อมูลเกิน 60 วัน" warning (see "Long tables & scroll-to-top
button" → "Audit sweep (2026-09-04)" for its explanatory tooltip) counts
assets whose `Asset.last_sync` hasn't moved in 60+ days — and
`last_sync` only ever updates when a human opens an asset-sync tool and
manually clicks submit (`legacy._submit()` only stamps it on
`action == "submit"`, never on a plain `getOptions`/`getAsset` lookup —
see `routers/legacy.py`). A machine in daily active use could still sit
"stale" for months, since ordinary use (turning it on, opening other
programs) never touches this at all. The user asked whether this daily
re-sync should live in the legacy PowerShell collector or in Endpoint
Smart Guard — **confirmed: Endpoint Smart Guard only**, since it already
runs continuously in the background (Process Control/USB Control need
it to) and already has an asset-sync client (`assetSync/
assetSyncClient.ts`) doing the identical `/exec` job — the legacy
collector is launched deliberately and rarely reopened once a machine is
set up, which is the actual reason this problem exists in the first
place.

**Built**: `client/dashboard/src/main/assetSync/dailyAssetSync.ts`'s
`runDailyAssetSyncIfDue(client)`, called once from `main/index.ts`'s
`app.whenReady()` handler right after `assetSyncClient` is constructed
— fire-and-forget (`.catch(() => {})`), never blocking startup.

- **Checked only at app start, never a background interval/poll loop of
  its own** — matches the "no continuous beaconing" reasoning already
  established for `EndpointBridge`'s own persistent-but-quiet connection
  (see "Endpoint Control" → "Phase 3, first attempt (superseded)"): this
  app already starts once per boot/login and stays resident, so "checked
  at every start, skip if already done today" is a good proxy for "once
  a day while the machine is genuinely in use" with zero new scheduled
  network activity.
- **Last-success timestamp persisted in a plain JSON file**
  (`asset-sync-state.json` under `app.getPath('userData')`, same tier as
  `AppSettingsService`'s own state file — not `%ProgramData%`, since it's
  a per-install cosmetic/scheduling detail, not a contract with the
  Windows Service) — `{lastSuccessAt: <epoch ms>}`, only ever updated
  **on a successful submit**. A failed attempt (server unreachable, not
  yet configured) leaves the timestamp untouched, so the very next app
  start tries again rather than waiting a full day from a failed attempt
  — an extra sync landing a day early is harmless (the server just
  overwrites the same row), so this deliberately favors "retry readily"
  over "strict once-per-24h."
- **Only ever re-submits an already-registered asset** — calls
  `client.getAsset(serial)` first and bails out silently unless
  `existing.asset.User` is non-empty (a real owner already on file, the
  same "non-empty User means owned" convention `ExistingAssetRecord`'s
  own doc comment already states). A never-registered machine (no
  record, or a stock/no-owner asset) has nothing safe to auto-fill —
  Department/Branch/Email need a human pick the first time — and is left
  entirely to System Info's existing manual flow, unchanged.
- **Resubmits fresh hardware info + the existing owner's fields
  unchanged** — rebuilds `AssetSubmitData` from a fresh
  `getAssetSystemInfo()` call (so CPU/RAM/storage/OS-build etc. stay
  current) plus `existing.asset`'s own User/Department/Branch/Email/
  Phone/TelegramChatId/Antivirus/AVExpireDate verbatim — never asks the
  user anything, never changes ownership. `StockOnly` is always sent
  `false`, since only an owned asset (this function's own precondition)
  ever reaches the submit call.
- **No IPC/renderer involvement at all** — this is a silent, main-process
  -only background action with no UI of its own (no toast, no visible
  status), matching the "auto" framing the user asked for.

**Tested**: `npm run typecheck` and `npm run build` both pass clean.
**Not tested**: an actual real submit against a live backend, or a real
multi-day run proving the "once per day" gating behaves correctly over
real elapsed time (no GUI display and no live Central server configured
this session) — confirm on a real machine with a real `.itkey` imported
and a real already-registered asset before relying on this: first launch
after import should trigger an immediate sync (no prior state file), a
second launch the same day should skip it (log/verify via the state
file's `lastSuccessAt`), and `Asset.last_sync` should visibly move on
the web dashboard after a real successful run.

**Follow-up, same day — auto-start at Windows login.** The daily-sync
feature above only ever runs when this app actually starts, and the
user asked a sharp follow-up question that exposed a real gap: **there
was no auto-start mechanism at all anywhere in this codebase** (searched
both the Electron app itself and `client/installer.iss` — neither
registers a Startup/Run entry). The app only ever ran because someone
ticked "Launch" right after install or manually reopened it — turning
the computer on was never the same thing as opening the program, so a
rebooted machine that nobody manually reopens would silently stop
running Process Control/USB Control enforcement *and* the daily sync
both, for as long as it stayed unopened. Confirmed with the user: fix
this by making Endpoint Smart Guard auto-start at every Windows login.

- **`main/index.ts`'s `app.whenReady()` now calls
  `app.setLoginItemSettings({ openAtLogin: true, args: ['--auto-launch'] })`**
  unconditionally on every real launch — cheap and idempotent (Electron/
  Windows no-ops if the value's already set), so this needs no separate
  "first run only" guard or Settings toggle.
- **`--auto-launch` is a custom CLI flag passed back by Windows on the
  login-triggered relaunch, checked via `process.argv.includes(...)`**
  (`isAutoLaunch`, computed at module scope) — deliberately not
  Electron's own `app.getLoginItemSettings().wasOpenedAtLogin`
  detection, which has real platform-specific quirks; a custom flag is
  unambiguous and matches this exact file's own existing convention for
  CLI-flag-driven behavior (`--is-another-instance-running`,
  `--check-uninstall-password-required`, `--verify-uninstall-password-file`
  — see the uninstall-CLI dispatch at the top of `main/index.ts`).
- **An auto-launched instance starts hidden in the tray instead of
  popping the window up** — `createWindow()`'s `ready-to-show` handler
  now only calls `mainWindow?.show()` when `!isAutoLaunch`. Deliberately
  **not** implemented by calling `performCloseToTray()` right after
  creation — that function has its own side effects (arms the lock,
  can show a Process Control nag) that assume a real "the user just
  closed this" moment, not "starting up already hidden"; skipping the
  initial `.show()` call is the simpler, correct equivalent. The window
  object still exists and is fully functional the moment it's revealed
  — the tray icon's existing `click` handler (`mainWindow?.show()` +
  `.focus()`) already works unchanged, no new code needed to make a
  hidden-since-launch window reopenable.
- **No Settings toggle to disable auto-start was requested or built** —
  if this ever needs to become opt-out, `openAtLogin` would need to
  become a stored, user-configurable value (same tier as
  `AppSettingsService`'s display-name setting) instead of a hardcoded
  `true` on every launch; don't add that speculatively without being
  asked.

**Tested**: `npm run typecheck` and `npm run build` both pass clean.
**Not tested**: an actual Windows login after a real install to confirm
the registered Startup entry actually exists (`shell:startup` / Task
Manager's Startup Apps tab) and that a login-triggered launch really
does arrive with `--auto-launch` and stays hidden — no real
install/reboot cycle available this session.

**Real rebuild, done in a later session (2026-09-07, same day)**: both
the daily-sync feature and the auto-start fix above had only ever been
verified via `npm run typecheck`/`npm run build` (compile-only, writes
to `out/`) — the actual distributable had gone stale. Rebuilt for real:
`npm run dist:win` in `client/dashboard` (fresh `dist/win-unpacked/
Endpoint Smart Guard.exe`), `dotnet publish -c Release -r win-x64
--self-contained false` in `client/process-control-service` (fresh
`publish/` output — this component's own source hadn't changed, but the
bundled installer needs a `publish/` folder to exist), then `ISCC.exe
client/installer.iss` — compiled clean, produced
`client/output/ITAssetSync-Setup-v5.3.exe`. Confirmed the new code
actually made it into the rebuilt bundle by grepping the compiled
`out/main/index.js` for `auto-launch`/`asset-sync-state`/
`runDailyAssetSyncIfDue` — all present (the previous `dist/win-unpacked`
build, dated Aug 31, predated both features entirely). **Still not
tested**: same gap as above — a real install/reboot cycle on a real or
disposable machine to confirm the Startup entry registers and a
login-triggered launch actually arrives hidden with `--auto-launch`, and
that the daily sync fires for real against a live backend.

Replaces the original Phase 3 design's manual "Central server" entry
form (a free-typed Server URL + API token pair in Settings) with a
Manager-driven, file-based enrollment flow — explicit user decision,
reached after a real security question ("if someone copies this token,
what does the RSA server-authenticity check actually protect against?"
— answer: it stops the client trusting a *fake server*, it does nothing
to stop a *valid* token being reused against the *real* server; that's
what this feature is actually for).

**Confirmed design, after two rounds of narrowing with the user:**
- **One shared token for every device, not per-device.** A per-device,
  individually-revocable token scheme (reusing the existing `ApiToken`
  Bearer-token model built for Phase B collector logins) was proposed
  first, but explicitly rejected — the user wants exactly one value
  across the whole fleet, where **regenerating immediately invalidates
  whatever was there before, everywhere at once** (an org-wide kill
  switch if a device's key file ever leaks — "generate a new one, the
  old one already stopped working, so it doesn't matter if whoever had
  it left"). This is deliberately simpler than `ApiToken`, and doesn't
  reuse it — `ApiToken` remains exactly what it was (per-user Bearer
  tokens for Phase B collector logins), untouched by this feature.
- **Stored as a plain DB-backed `Setting` value**
  (`runtime_config.KEY_ENDPOINT_API_TOKEN`, via the same
  `get_value()`/`set_value()` pattern as the Telegram bot token / SMTP
  password), compared directly (`token == runtime_config
  .endpoint_api_token(db)`) wherever device auth already happens — same
  as the static `.env` `API_TOKEN` it sits alongside. **Not hashed** —
  consistent with how the static token and other DB-stored secrets
  (SMTP password, TOTP secrets) already work in this app; see
  `runtime_config.py`'s own module docstring on the DB already being
  inside the trust boundary.
- **Checked ALONGSIDE the static `.env` `API_TOKEN`, never replacing
  it**, in all three device-auth checkpoints: `legacy.exec_endpoint()`,
  `routers/endpoint.py`'s `require_device_auth()`, and the `/api/endpoint
  /ws` websocket handshake. This keeps every already-deployed PowerShell
  collector `.exe` (built with the static token baked into
  `config.json`) working untouched — this feature is additive, not a
  migration.
- **Web UI**: a new "Generate Api Key" card inside the existing
  Settings → Endpoint Control tab (`?tab=endpoint`, already
  supervisor-only end to end, so no new gating needed) —
  `POST /settings/endpoint/api-key/generate` (`require_supervisor()`)
  generates a fresh `secrets.token_urlsafe(32)`, overwrites the DB
  value, and re-renders the settings page with the raw token shown/
  downloadable **exactly once, in that one response only** — same
  "shown once, never retrievable again" convention as the recovery
  code / TOTP setup secret elsewhere in this app. A plain `confirm()`
  fires before generating whenever a key already exists (regenerating
  is disruptive — every device on the old file needs a new one — but
  reversible-by-redo, not a typed-word-modal-tier action).
- **Download file format**: base64-encoded JSON
  (`{"serverUrl": ..., "token": ...}`), built and downloaded
  client-side via a `data:` URI (`<a download>`, matching this app's
  other client-side "download a generated value" patterns), extension
  `.itkey`. This is **obfuscation, not real cryptography** — deliberate,
  discussed tradeoff: a passphrase-based encryption scheme was
  considered and rejected as adding friction with no real gain here,
  since the actual security boundary is "only a Manager can generate
  it" + "old values die immediately on regenerate", not keeping the
  file's *contents* secret from a sophisticated attacker who already
  has the file.

**Dashboard side (`client/dashboard/`) — this REPLACES the "Central
server" manual entry form, not a mode alongside it:**
- `EndpointBridgeConfigService` (`main/endpointBridge/
  endpointBridgeConfig.ts`) rewritten: the stored config file
  (`endpoint-bridge-config.bin`, renamed from the old plaintext `.json`
  — a fresh file, not migrated, since the old plaintext config held at
  most a URL with no real secret in any deployment so far) is now
  **encrypted at rest via `safeStorage`** (Windows DPAPI, tied to this
  Windows user account) — same mechanism `LockManager`/`LogStore`
  already use for the lock password / log encryption key. This stops a
  plain copy of the config file (backup, USB stick, another machine)
  from handing over a readable token; it does **not** protect against
  something with a live, decryption-capable session on this exact
  machine/user account — a different threat this can't address, same
  caveat as every other `safeStorage` use in this app.
- **The real token never round-trips to the renderer, ever, not even to
  redisplay it** — `getView()` returns only `{apiBaseUrl, hasApiToken}`
  (`EndpointBridgeConfigView`), never the actual value; only `get()`
  (main-process consumers — `assetSyncClient.ts`, `EndpointBridge`'s
  websocket connection) sees the real config. This was itself a
  standalone bug fix along the way: the OLD manual-entry form fetched
  and displayed the real token in a `PasswordField` with a hold-to-
  reveal eye button — the eye button only hid it visually; the real
  value was already sitting in the renderer's React state/DevTools
  regardless of whether it was ever pressed. Removing the manual-entry
  form entirely (see below) made this moot, but the principle — a real
  access-control credential must never be sent to the renderer just to
  redisplay it — applies to any future secret this app manages too.
- **`setConfig`/`getConfig` IPC replaced with `getStatus`/
  `importApiKeyFile`.** `importApiKeyFile()` opens a native
  `dialog.showOpenDialog` file picker (filtered to `.itkey`), reads +
  base64-decodes + JSON-parses the file, validates the
  `{serverUrl, token}` shape, and saves via
  `EndpointBridgeConfigService.setFromKeyFile()`. There is no manual
  URL/token text-entry anywhere in this app any more.
- **New first-run gate, `ApiKeyGate.tsx`** — shown in `App.tsx` right
  after the existing `LockScreen` password/recovery-code setup
  completes (`status.state === 'unlocked'`), for as long as
  `endpointBridge.getStatus().hasApiToken` is false. Deliberately no
  skip/cancel path — "without a real server URL + token this app has
  nothing to talk to, so there is nothing useful it could do in the
  meantime anyway" was the reasoning; matches the user's explicit
  requirement that the app must be unusable until a valid file is
  imported. Once imported, the app proceeds to the normal `HashRouter`
  and never asks again (same persistence model as `LockScreen`'s
  password).
- **Settings page's old "Central server" card replaced** with a
  read-only status line (current `apiBaseUrl`, or "not configured") plus
  an "Import Api Key file" button — for the case a Manager regenerates
  the key later and this device needs the new file. No way to type a
  URL/token by hand exists anywhere in the UI.

**Tested (backend only, via a real `fastapi.testclient.TestClient` run
against a temp SQLite DB)**: generate → raw token appears in that one
response and persists in the `Setting` row; the static `.env` token
still authenticates `/exec`; the newly generated token authenticates
both `/exec` and the `/api/endpoint/ws` websocket; a bogus token is
rejected on both; regenerating immediately invalidates the previous
token everywhere while the new one works; a non-supervisor (Admin role)
gets a 403 attempting to generate. **Not tested**: the dashboard side
end-to-end (no GUI display this session) — confirm the real click-through
(Generate on the web → download `.itkey` → fresh install's `ApiKeyGate`
→ import → app proceeds → asset sync / websocket actually connect) on a
real machine before relying on it.

### Real production bug (2026-08-29, later): downloaded `.itkey` file always failed to import

**Reported by the user**: imported a freshly-downloaded `.itkey` file into
`ApiKeyGate.tsx` and got "That file isn't a valid Api Key file." every
time, on the very first real attempt to use this feature end-to-end (the
"Not tested" gap flagged directly above this section — confirmed to have
actually been broken, not just untested).

**Root cause: a `data:...;base64,<encoded>` URI does not save the base64
*text* to disk — it saves the *decoded* bytes.** `settings.html`'s
download script built the file this way on purpose (see "Download file
format" above — the intent was an obfuscated, not-plaintext-at-a-glance
file), but a `data:` URI's `;base64,` marker tells the browser "this
payload is base64-encoded", so when `<a download>` saves it, the browser
decodes it first — the actual downloaded `.itkey` file therefore
contained the **plain JSON text** (`{"serverUrl":...,"token":...}`), not
the base64 string the filename/design intended. Meanwhile
`main/index.ts`'s `endpointBridge:import-api-key-file` handler reads the
file's raw text and unconditionally `Buffer.from(raw, 'base64')`s it,
expecting *that* to be the base64 layer — base64-decoding plain JSON text
produces garbage, `JSON.parse` throws, and the importer reports
`invalid_file`. Every `.itkey` ever downloaded before this fix is
affected; there was no scenario where this worked.

**Fixed** in `settings.html`'s download script: build a `Blob` from the
base64 string and download it via `URL.createObjectURL(blob)` instead of
a base64 `data:` URI — a Blob's bytes are saved exactly as given, with no
implicit decode step. `main/index.ts`'s import side was already correct
and needed no change. **Requires a backend redeploy
(`docker compose up -d --build app`) and a fresh "Generate Api Key" —
any `.itkey` file downloaded before this fix is unrecoverably broken and
must be regenerated, not just re-downloaded.**

**Lesson for any future "download a generated value as an obfuscated
file" feature in this app**: a base64 `data:` URI is for embedding
already-base64-encoded *binary content* (an image, a PDF) so the browser
renders/saves the *decoded* result — it is the wrong tool whenever the
goal is a file whose saved bytes must literally *be* the base64 string.
Use a `Blob([theString])` + `URL.createObjectURL()` for that case instead.

### `endpoint_api_token_generated_at` / `_generated_by` (2026-08-29, later)

Added at the user's request, right after the bug above was fixed — the
"Generate Api Key" card had no way to tell whether the currently-active
key was generated five minutes ago or a year ago, or by whom.

- Two new flat `Setting` keys, same `get_value()`/`set_value()` pattern as
  every other runtime config value: `KEY_ENDPOINT_API_TOKEN_GENERATED_AT`
  (an ISO datetime string) and `KEY_ENDPOINT_API_TOKEN_GENERATED_BY` (the
  generating user's `username`, read from `request.session.get("user")`
  at the moment `/settings/endpoint/api-key/generate` runs). Both are
  stamped alongside `KEY_ENDPOINT_API_TOKEN` in the same request/commit —
  **purely informational**, never read by any auth/expiry check.
  `runtime_config.endpoint_api_token_generated_at(db)` parses the stored
  string back to a `datetime` (returns `None` if empty/unparseable, e.g. a
  key generated before this existed).
- Rendered on `/settings?tab=endpoint` next to the "ตั้งค่าไว้แล้ว" badge
  as "(สร้างล่าสุด: dd/mm/yyyy HH:MM โดย \<username\>)" — same
  `strftime('%d/%m/%Y %H:%M')` convention every other timestamp display in
  this app already uses (see `endpoint_control_detail.html`). Only
  rendered when present, so a pre-existing key from before this change
  just shows the bare badge with no parenthetical, no error.
- No DB migration — both are plain new rows in the existing `settings`
  key/value table, not new columns.

### Remove Widgets button (2026-10-23)

User request: a Windows Setting button that runs
`winget uninstall "Windows Web Experience Pack"` (the Windows 11 Widgets board and
taskbar weather) with an admin prompt. `removeWebExperiencePack()` in
`windowsSettingService.ts` runs `winget uninstall --name 'Windows Web Experience Pack'
--exact --accept-source-agreements` in a new elevated console (`-NoExit`, so the result
stays readable). It goes through the same hidden `Start-Process -Verb RunAs` shim as
SmartCleanAI, now shared as `launchElevatedPowerShell()`. Windows shows its normal UAC
prompt; declining it does nothing.

- Matched by exact name (`--exact`), never a partial match, per the global rule to
  remove only the named package. The msstore ID (`9MSSGKG348SP`) couldn't be confirmed
  on the dev machine (package not installed there), so the name is used.
- The tab asks for confirmation first, like SmartCleanAI. The confirm text says the UAC
  window will appear and that the pack can be reinstalled from Microsoft Store.
- **Tested**: typecheck + build clean. The command's quoting was checked by running the
  same shim shape with read-only `winget list` (no elevation): winget received the
  full quoted name. **Not tested**: a real uninstall on a machine that has the pack.

### Every admin action uses one confirm + UAC pattern (2026-10-23)

User request: features that need admin rights should all prompt the same way
as the Widgets button. `WindowsSettingTab.tsx` now has one
`ElevatedActionCard` used by **winget update, SmartCleanAI and Remove
Widgets**: click → in-app confirm (each item's own text + the shared
`windowsSetting.adminPrompt` line) → Windows UAC → a new console via
`launchElevatedPowerShell()` (`-NoExit`, so the result stays readable) → the
card shows `windowsSetting.launched`.

- **winget changed the most**: it used to run unelevated inside the app with
  streamed output (`onWingetOutput`/`onWingetDone` IPC). That path is deleted;
  it now runs `winget upgrade --all --include-unknown --silent
  --accept-package-agreements --accept-source-agreements` in the elevated
  console, so machine-wide packages can update. Tradeoff: no in-app log, and
  if the UAC credentials belong to a different account, that account's
  per-user packages are the ones updated.
- Deep-link items need no change: Rename PC and Local account password
  already trigger Windows' own UAC through their manifests; the rest don't
  need admin.
- **Tested**: typecheck + build clean; the winget command string was run
  through the same shim shape (non-elevated, `winget upgrade` without
  `--all`, read-only) and winget received it intact.

### Uninstall closes a running dashboard itself after the password (2026-10-23)

Real user report: with the dashboard in the tray, the uninstaller said "still running",
and the dashboard window popped open on its LockScreen. The admin typed the password
there, which only *unlocked* the app, so the uninstaller kept saying "still running"
until the process was killed in Task Manager. The cause was the uninstaller's
`--is-another-instance-running` probe: requestSingleInstanceLock() fires the running
instance's 'second-instance' event, and that handler showed the window.

- Probes now pass `additionalData: { uninstallProbe: true }` and the 'second-instance'
  handler ignores them, so no window pops.
- New flag `--quit-running-instance-file <path>` sends `{ quitForUninstall: password }`.
  The running instance checks the password itself with `attemptVerifyPassword` (same
  lockout as everywhere). If it matches, it quits like a confirmed tray Quit: Process
  Control off, auto-launch off, `app.quit()`. A wrong password is ignored, so the flag
  can't bypass the quit lock.
- `installer.iss` `InitializeUninstall()` order is now: collector check, then the
  password dialog, then `QuitDashboardForUninstall()` (waits up to 15s). The old "quit it
  from the tray, then Retry" loop is only the fallback. Install/upgrade
  (`PrepareToInstall`) is unchanged.
- **Tested** with the unpacked build and a temporary test password (the real
  `lock-state.bin` was backed up and restored afterwards):
  - A probe against the hidden instance returns 0 and no window appears.
  - A quit request with the wrong password leaves it running; with the right password
    it exits at once.
  - A quit request with nothing running returns 1.
  - A plain relaunch still shows the window.
  - The Inno script compiles (v5.15).
- **Not tested**: a real install and uninstall through the compiled setup.
- Testing gotcha: a shell started from VS Code carries `ELECTRON_RUN_AS_NODE=1`, which
  makes the packaged exe run as plain Node (exit code 9 on any flag). Unset it before
  running the exe from a terminal.

### finishSetup() no longer unlocks on its own (2026-10-23, IT-Tools v5.16 / dashboard 2.0.11)

Found while testing the uninstall fix: `lock:finish-setup`, and so
`window.api.lock.finishSetup()`, set the lock to 'unlocked' with no check at all. Any
caller could unlock a password-protected dashboard without the password. Confirmed on the
unpacked build before the fix.

`LockManager` now has an in-memory, one-shot `setupUnlockPending`. It is set only by a
successful `setInitialPassword()` or `resetPasswordWithRecoveryCode()`, and the next
`finishSetup()` consumes it. Without it, `finishSetup()` returns the status unchanged. The
LockScreen's two real callers (after showing the recovery code) are unaffected.

**Tested** on the unpacked build (real `lock-state.bin` backed up and restored):
- `finishSetup()` with nothing pending stays locked.
- After setting a password it unlocks once.
- After `lockNow()` it stays locked again.
- `unlock(password)` still works.

## Battery health in System Info (2026-11-25, dashboard 2.0.13 / bundle 5.18)

`ASSET_SYSTEM_INFO_SCRIPT` (assetInfoService.ts) adds `BatteryHealth`; System Info shows it as
"สุขภาพแบตเตอรี่" and re-reads it every time the page opens (the script runs on each mount, nothing
cached). Sent with the manual submit and the daily auto-sync (which spreads all hardware fields).
Gotchas: the script is a plain JS template literal, so Windows paths need `\` (a single `\S`
silently becomes `S`); powercfg's console line must be discarded or the JSON parse fails. Full
design in `assets-employees.md` "Battery health".

## RustDesk update prompt (2026-12-14, dashboard 2.0.14 / bundle 5.19)

Banner after unlock when a newer RustDesk exists — design, limits and the service-side re-apply
are in `remote-support.md` ("Update prompt in the dashboard", "Re-apply after a RustDesk update").
