# Endpoint Control (backend side)

> Split out of `CLAUDE.md` on 2026-10-23, content unchanged. A quoted
> section name like "see X" refers to a `## X` heading in one of the
> files in this folder; find it with `grep -rn "## X" docs/dev-notes`.

## Endpoint Control (install blocking + activity-log pull)

### Status checkpoint (2026-08-29) — Phase 3 (WebSocket redesign) shipped, read this first

**Supersedes the "Phase 3, redesigned" design-only section further below**
— that section's "concrete shape agreed on so far" and "open, unresolved
for next session" lists are now history (mostly implemented as sketched;
a few points were deliberately resolved differently once actually
building them surfaced a better shape). Not committed yet — review the
diff before committing.

**Done this session, in order:**

1. **Reverted the Phase 3 first-attempt networking** (see "Phase 3, first
   attempt (superseded)" below) for real, not just in prose:
   `client/process-control-service/EndpointNetworkWorker.cs` deleted
   (backed up outside the repo, not committed anywhere — it was never
   committed to begin with) and `Program.cs` /
   `ProcessControlService.csproj` / `appsettings.json` /
   `appsettings.Development.json` reverted via `git checkout --` back to
   their last-committed state. `client/process-control-service/` is back
   to zero network code, exactly as the redesign called for.
2. **Backend: the persistent-connection design, built and end-to-end
   tested** — `platform/backend/app/routers/endpoint.py` gained
   `@router.websocket("/ws")` (full path `/api/endpoint/ws`), and
   `endpoint_control.py` gained the in-process connection registry
   (`register_connection`/`unregister_connection`/`is_connected`/
   `connected_serials` — a plain `dict[str, WebSocket]`, safe because
   `platform/backend/Dockerfile`'s CMD is bare `uvicorn app.main:app`
   with no `--workers`, confirmed still true) plus `push_export_request()`
   and a new alert function, `fire_install_activity_alert()`. Message
   protocol, as actually implemented:
   - Auth is the query-param static secret only (`?serial=...&token=...`)
     — a background dashboard process has no browser session/Bearer
     token to present. A bad token or unknown serial closes the socket
     immediately (`4401`/`4404`).
   - On connect: stamps `EndpointDeviceStatus.last_seen_at` (kept as a
     passive last-seen audit trail, see below) and immediately pushes any
     already-PENDING `EndpointLogExport` for that asset — this, not a
     poll loop, is what makes "catch up after being offline" work.
   - Device → server: `export_result` (`{exportId, csv}` or `{exportId,
     error}`), `install_activity` (`{added, removed}` — the dashboard's
     own Pause Review diff), `ping` (replied `pong`).
   - Server → device: `export_request` (`{exportId, dateFrom, dateTo}`),
     pushed either immediately on connect (pending export) or the moment
     a Manager requests one while the device is already connected.
3. **Dropped the `asyncio.Future`/await-for-reply design** that the
   "concrete shape" section below had sketched for
   `settings_endpoint_request_export()` — building the "must not block
   navigation" UI/UX requirement (also below) made it clear that design
   was self-contradictory: awaiting the device's reply *inside* the HTTP
   handler, even on a background asyncio Future, still makes that HTTP
   response (and therefore the browser tab, for a normal `fetch` await)
   wait up to the timeout. The route that actually shipped is simpler and
   correct instead: `POST /settings/endpoint/request-export` creates the
   `EndpointLogExport` row, pushes it immediately if the device is
   connected (fire-and-forget from the route's own point of view), and
   returns right away with `{ok, exportId, connected}` — no waiting, no
   `asyncio.Future`/`_pending_export_replies` map. The websocket handler
   updates the DB row the moment `export_result` actually arrives,
   *independent* of whether any HTTP request is still around to care. A
   new `GET /settings/endpoint/export/{export_id}/status` route lets the
   browser poll for that completion instead.
4. **"Online" is now genuinely live, not a last-poll timestamp** — both
   `endpoint_control_list()` and `endpoint_control_detail()` in `web.py`
   now compute the online badge via `endpoint_control.is_connected(asset
   .serial_number)`. Resolves the "retire vs. keep `EndpointDeviceStatus`"
   open question from before: **kept**, as a passive last-seen audit
   trail (`touch_device_status()` still stamps it on every connect), just
   no longer what drives the badge. `/endpoint-control`'s list page needed
   no progress UI at all for this, as predicted — it's a plain "รีเฟรช"
   link, since a reload already reflects live registry state.
5. **`endpoint_control_detail.html`'s export-request form is now
   `fetch`-driven with a simulated progress bar** — posts via `fetch`
   (not a normal form submit, so the tab is never frozen), then polls the
   new status route every 1.5s, filling toward 90% and jumping to 100% on
   completion (same "no real byte-level progress exists, so simulate and
   snap to 100%" pattern the PowerShell collector's item 4/8 progress
   bars already use). Gives up animating after a 20s window if the device
   hasn't replied yet — the export itself stays PENDING regardless (untouched,
   not cancelled) and will complete automatically the moment that device
   next connects, same as if the admin had simply navigated away.
6. **New `WebNotificationKind.ENDPOINT_INSTALL_ACTIVITY`** +
   `endpoint_control.fire_install_activity_alert(db, asset, added,
   removed)` — fired from the websocket handler's `install_activity`
   branch. Same Manager-only / `notifyEnabled` gate as `fire_block_alert()`,
   but a **separate** notification kind (this is a diff report, not a
   single blocked attempt) and explicitly no-ops on an empty diff (the
   "just turned protection on" report carries no diff at all — see next
   point).
7. **Dashboard-side (`client/dashboard/`), new
   `src/main/endpointBridge/{endpointBridgeConfig.ts,endpointBridge.ts}`**:
   - `EndpointBridgeConfigService` — same "plain JSON file under
     `app.getPath('userData')`, live-editable, no reinstall" pattern as
     `appSettings.ts` (see "UI redesign" → design-system precedent
     elsewhere in this file, and Phase 2's own `AppSettingsService`).
     Resolves the "where does config live" open question: **runtime file,
     not a build-time bake** — this dashboard has no per-org build
     pipeline the way the PowerShell collector's `client/config.json`
     does, so baking it in wasn't actually available as an option. Empty
     by default (`apiBaseUrl: '', apiToken: ''`) — the bridge is inert
     until an admin fills this in.
   - `EndpointBridge` — the actual persistent client, using the `ws`
     npm package (added as a real dependency, `^8.18.0`, plus
     `@types/ws` — Electron 31's bundled Node has no stable global
     `WebSocket` client). Exponential-backoff reconnect (3s doubling to a
     60s ceiling) and a 25s keepalive `ping`. Device identity reuses
     `systemInfoService.getHardwareInfo().serialNumber` — no new WMI
     call. `reportInstallActivity(added, removed)` is the one method
     `main/index.ts` calls into; everything else (connect lifecycle,
     `export_request` → CSV reply) is internal.
   - Export replies are built from `monitoringService.getEventsInRange()`
     + `eventsToCsv()` — **all** LogStore categories (app-session, system,
     process-blocked, file-opened, USB), not just process-blocked events,
     per the redesign's own instruction. This is simpler than the
     reverted `EndpointNetworkWorker.cs`'s two-section CSV (which had to
     stitch together two separate `.jsonl` files) precisely because
     `LogStore` already unifies every category in one place.
   - Wired into `main/index.ts`: starts/stops alongside
     `monitoringService`/`processControlService`/`usbControlService`.
     `processControlService.onPauseReviewReady` now also calls
     `endpointBridge.reportInstallActivity(diff.added, diff.removed)`
     (the real, possibly-non-empty diff). The `processControl:enable`
     IPC handler checks `processControlService.getStatus().rules.enabled`
     **before** calling `.enable()` and, only on a genuine
     disabled→enabled transition, reports an *empty*-diff
     `install_activity` right there — deliberately **not** wired via a
     generic `onStatusChanged` listener, because `resumeNow()`/
     `resumeFromPause()` also flip `rules.enabled` true and already
     report their own (possibly real) diff via `onPauseReviewReady`; a
     generic edge-trigger would have double-reported that same
     transition.
   - A "Central server" card was added to the dashboard's own
     `SettingsPage.tsx` (apiBaseUrl + apiToken, same save-card shape as
     the Displayed Name card right above it) so this is actually
     configurable without editing a JSON file by hand. New i18n keys in
     both `en.json`/`th.json`. `npm run typecheck` and `npm run build`
     both pass clean.
8. **`/api/endpoint/rules`, `/api/endpoint/alert`, `/api/endpoint/log-upload`
   (the original REST routes) were left in place, not deleted.** Nothing
   currently calls them — `process-control-service`'s `Worker.cs` still
   has zero network code by design (stays purely local; see the
   architecture pivot below) — but deleting working code on a guess about
   future need wasn't judged worth the risk this session. Revisit only as
   part of the Phase 4 Settings-tab simplification below, not casually.

**A real bug was caught by writing the end-to-end test, not by code
review** — same lesson the 2026-08-19 checkpoint already learned once for
a different mistake (missing `db.commit()`): the first draft of the
websocket handler carried the loaded `Asset` ORM object itself across
every subsequent `with SessionLocal() as db:` block for the connection's
entire lifetime (which can be hours). `fire_install_activity_alert()`
accesses `asset.employee` — a lazy-loaded relationship — and the
`Asset` was detached the instant the `with` block that first loaded it
exited, so this would have raised `DetachedInstanceError` the first time
a real `install_activity` message arrived on a connection that had been
open for more than one `with` block. Fixed by carrying only `asset_id`
(a plain int, safe across sessions) for the life of the connection and
re-querying a fresh `Asset` inside the one short-lived session block that
actually needs `.employee` (`db.get(Asset, asset_id)` right there, not a
detached reference from connect time).

**Tested**: end-to-end via `fastapi.testclient.TestClient` against a real
temp SQLite DB (same convention the 2026-08-19 checkpoint set) — bad
token / unknown serial both close the socket; a valid connect registers
in `is_connected()`; `ping`/`pong`; an `install_activity` message with a
real diff fans out one `Notification` per active supervisor (correctly
zero for an empty diff); disconnect unregisters; an export requested
while the device is offline stays `pending` and is pushed the instant
that device's next connection arrives; an export requested while already
connected pushes immediately. All passed. **Not tested**: the actual
Electron dashboard's `ws` client against a real backend (only `tsc`
`--noEmit` and a full `electron-vite build` were run — both clean, which
confirms every import/type resolves and the bundle produces output, not
that a real connection round-trips) — confirm the full loop (dashboard
launches → connects → shows up in `/endpoint-control` as online → a
requested export completes) on a real machine with a real
`apiBaseUrl`/`apiToken` configured before relying on this.

### Phase 4 (2026-08-29, same day) — Settings tab simplified, done

Done as its own follow-up in the same session, once Phase 3 above had
already shipped and been tested. Implements exactly what the "Not yet
built" list right below used to say, and **does** decide the
`/api/endpoint/rules` question it deferred: deleted.

- **`endpoint_control.py`'s `get_rules()`/`set_rules()`/`DEFAULT_RULES`/
  `KEY_RULES` are gone entirely** — replaced with two flat functions,
  `notify_enabled(db)` / `set_notify_enabled(db, enabled)`, storing a
  plain `"1"`/`"0"` string under a new `Setting` key
  (`endpoint_notify_enabled`), the same style as the sibling
  `get_export_ttl_hours()`/`set_export_ttl_hours()` right next to them —
  not a JSON blob for a single boolean. Confirmed via grep before
  removing anything that `rules["enabled"]` (the org-wide enforcement
  toggle) and `trustedFolders`/`blockedFilenames`/`commandPatterns` were
  read by **nothing** except the settings-tab UI and the now-deleted
  `GET /api/endpoint/rules` route — no enforcement logic anywhere
  (dashboard-side or Worker.cs) ever consulted the central copy, which is
  exactly what "no longer authoritative anywhere" meant. `fire_block_alert()`
  and `fire_install_activity_alert()` both switched from
  `get_rules(db).get("notifyEnabled", True)` to `notify_enabled(db)`.
- **`GET /api/endpoint/rules` deleted from `routers/endpoint.py`** — the
  poll-based rules/pending-export discovery route, fully superseded by
  `/ws`'s on-connect push (see the Phase 3 checkpoint above). `/alert`
  and `/log-upload` were **not** touched — left in place for the same
  reason documented at Phase 3 (a plausible future tier-2 real-time block
  alert from `Worker.cs`, a genuinely different concern from `/ws`'s
  `install_activity` diff), not an oversight.
- **`POST /settings/endpoint/rules` renamed to `POST
  /settings/endpoint/notify`** and trimmed to a single `notify_enabled`
  form field (was `enabled`/`notify_enabled`/`trusted_folders`/
  `blocked_filenames`/`command_patterns`). `settings.html`'s Endpoint
  Control tab lost the entire "กฎการบล็อกการติดตั้งโปรแกรม" card's
  enabled-toggle + three textareas, replaced by one smaller "การแจ้งเตือน"
  card holding just the notify switch, with a one-line note that block
  rules now live on each device's own dashboard. The "อายุไฟล์ที่ดึงมา"
  (export TTL) card is untouched.
- **`_settings_page_ctx()`'s `endpoint_ctx` trimmed** to
  `endpoint_notify_enabled` + `endpoint_export_ttl_hours` only.
- **End-to-end tested** via `TestClient` against a real temp SQLite DB:
  `GET /api/endpoint/rules` now 404s; `/settings?tab=endpoint` renders
  with the old `enabled`/`trusted_folders` fields verifiably absent from
  the HTML; `POST /settings/endpoint/notify` flips `notify_enabled(db)`
  both directions; the old `POST /settings/endpoint/rules` path 404s. Also
  re-ran the full Phase 3 websocket smoke test unchanged as a regression
  check (bad token/unknown serial reject, connect/registry, ping-pong,
  install_activity notification fan-out, offline/online export flow) —
  all still passed, confirming this refactor didn't disturb Phase 3.

### Per-device enforcement status (2026-08-29, same day) — read-only, done

Confirmed with the user explicitly: the central backend gets **read-only
visibility** into each device's local Process Control on/off state, not
remote control — Phase 3's local-primary pivot already made each device's
own dashboard the sole place enforcement is actually toggled, and that
stays true. This only adds *reporting*.

- **`EndpointDeviceStatus` gained a new nullable column,
  `process_control_enabled`** (`Boolean`, `None` = "never reported").
  Needs a real `ALTER TABLE` on any deployment that already has this
  table from before this column existed (see the DB migration note next
  to the model) — unlike the table itself, `create_all()` won't add a
  missing column to an existing table.
- **New websocket message, device → server: `{"type": "status",
  "enabled": bool}`** — handled in `routers/endpoint.py`'s `/ws` handler
  by calling the new `endpoint_control.set_enforcement_status(db,
  asset_id, enabled)`. Never writes anything back to the device; purely
  records what it reported.
- **`endpoint_control.device_statuses()` now returns the whole
  `EndpointDeviceStatus` row** per asset id instead of just
  `last_seen_at` — both call sites in `web.py`
  (`endpoint_control_list()`/`endpoint_control_detail()`) updated to read
  `.last_seen_at`/`.process_control_enabled` off it.
- **UI**: `/endpoint-control`'s device cards and `/endpoint-control/{id}`'s
  status card both show a three-state badge — "เปิดการป้องกัน" (green),
  "ปิดการป้องกัน" (red), or "ยังไม่มีรายงาน"/"ยังไม่มีรายงาน" (grey, `None`)
  — with a one-line note on the detail page that this is status *only*,
  control still lives on the device's own dashboard.
- **Dashboard-side**: `EndpointBridge.reportEnforcementStatus(enabled)`
  is called from `main/index.ts`'s existing
  `processControlService.onStatusChanged` listener for live updates, and
  the constructor also takes a `getEnforcementStatus: () => boolean`
  getter (`() => processControlService.getStatus().rules.enabled`) that
  fires once on every successful `ws.on('open')` — so a fresh or
  reconnected connection always reports current truth immediately,
  without needing a message queue for anything sent while disconnected
  (same "best-effort, no queue" philosophy as `reportInstallActivity()`).
- **Tested** via `TestClient` against a real temp SQLite DB: a `status`
  message updates `device_statuses()`'s returned row correctly in both
  directions (True/False), and both `/endpoint-control` and
  `/endpoint-control/{id}` render the correct badge text after each. All
  passed. `npm run typecheck` on the dashboard also passed clean after
  the `EndpointBridge` constructor signature change.

### Phase 5 (2026-08-29, same day) — bundled installer, done

Confirmed with the user explicitly (this was flagged as a real
architectural fork, not a "sensible default" call): **one combined Inno
Setup installer**, exactly as this file's own Phase 5 description said —
not two separate installers coordinated some other way. This is a real,
deliberate reversal of the collector's previous portable/no-admin/USB
distribution model, not an oversight — see "Common tasks" above for the
full new build sequence and the two reversed decisions it documents.

- **`client/installer.iss` rewritten** to bundle all three components:
  the collector at `{app}\ITAssetSync.exe` (root, unchanged relative
  position — its session-cache-next-to-the-exe logic and baked-in icon
  don't care about the parent folder), the dashboard's unpacked Electron
  build at `{app}\Dashboard\*`, and process-control-service's publish
  output at `{app}\Service\*`. `AppId` kept **unchanged** from the
  collector-only version (`{{704978EA-2B8A-4DB4-A4E4-7E190F1C866D}`) so
  Windows' installer registry still recognizes this as an upgrade of the
  same product, not a fresh install alongside an old one.
- **Service registration** (`sc.exe create`/`description`/`sdset`/
  `failure`/`failureflag`/`start` in `[Run]`, stop+delete in
  `[UninstallRun]`) copied verbatim from the already-proven pattern in
  `client/dashboard/installer/installer.iss` (kept as its own separate,
  standalone installer for anyone who wants just the dashboard+service
  without the collector — not deleted).
- **Running-app protection, for both apps, not just the dashboard**:
  `IsCollectorRunning()` uses Inno's built-in `CheckForMutexes()` against
  the collector's own `Global\ITAssetSync_SingleInstance` named Mutex
  (see ITAssetSync.ps1's "Single-instance guard") — no CLI flag needed
  for this one, unlike the dashboard, whose single-instance guard is
  Electron's `requestSingleInstanceLock()`, not a raw kernel Mutex Inno
  could check directly, so it still goes through its existing hidden
  `--is-another-instance-running` flag. Both checks run before install
  (`PrepareToInstall`) and before uninstall (`InitializeUninstall`), via
  one shared `WaitUntilAppsClosed()` retry/cancel loop — explicit
  `CheckForMutexes()` calls at both points rather than relying on the
  `[Setup] AppMutex` directive (which some Inno versions only check at
  install time, not uninstall) for the collector side.
  Uninstall stays password-gated the same way the standalone dashboard
  installer already did (unchanged verify-password-file flow via the
  dashboard's own `--check-uninstall-password-required`/
  `--verify-uninstall-password-file` flags), just repointed at
  `{app}\Dashboard\Endpoint Smart Guard.exe`. The collector has no
  equivalent password concept, so only the dashboard gates uninstall.
- **`PrivilegesRequired=admin`**, `DefaultDirName={autopf}\ITAssetSync`
  (was `lowest` / `{localappdata}\Programs\ITAssetSync`).
  `AllowRootDirectory=yes` removed (installing a service to a USB root
  makes no sense). `[Tasks] desktopicon` is back, covering both apps —
  removed at the collector's own request when it was portable-only, but
  that reasoning doesn't apply to a fixed Program-Files install.
- **Verified by actually compiling it**, not just review: built all
  three components for real on this machine (`build.ps1`; `npm run
  dist:win` in `client/dashboard`, which had already produced
  `dist\win-unpacked\Endpoint Smart Guard.exe` from an earlier session;
  `dotnet publish -c Release -r win-x64 --self-contained false` in
  `client/process-control-service`, freshly run this session) and ran
  the real `ISCC.exe` against the rewritten script — compiled clean,
  produced a real `client\output\ITAssetSync-Setup-v5.0.exe`.

### Collector dropped from the bundle (2026-08-29, same day, later)

**Real install, done for the first time** (the "not run" gap the Phase 5
write-up above flagged) surfaced a real, confirmed UX bug: the finish
page showed two separate "Launch X" checkboxes — "Launch IT Asset Sync"
(the collector) and "Launch Endpoint Smart Guard" — with two separate
desktop icons to match. Explicit user decision once this was seen for
real: **drop the collector from the bundled installer entirely.** By the
time Phase 5 was originally built, the collector still had unique
functionality (Windows Config) the dashboard couldn't yet replace, which
justified installing it as a genuine second program. Phase 2 (Windows
Setting, deep-links) closed that gap in a later session, so keeping it
as a co-equal, separately-launched program stopped making sense the
moment "one program" was actually true — the two-icon finish page was
simply the first place that became visible.

- **`client/installer.iss`**: the collector's `[Files]` entry, both its
  `[Icons]` (Start Menu + desktop), and its `[Run]` "Launch" line are all
  gone. `UninstallDisplayIcon` repointed from the (no-longer-installed)
  collector exe to the dashboard exe.
- **`MyCollectorExeName`/`MyCollectorMutex` are kept, not deleted** —
  purely for **upgrade cleanup**: a machine that installed an *older*
  version of this same installer (same `AppId`, so Inno treats a
  same-machine re-run as an upgrade, not a fresh install) may still have
  a leftover `ITAssetSync.exe` + its shortcuts on disk, which Inno does
  **not** remove automatically just because the new script no longer
  declares them. A new `[InstallDelete]` block removes the leftover exe
  and both shortcut files; `IsCollectorRunning()`'s mutex check (still
  called from `WaitUntilAppsClosed()`) guards against trying to delete a
  copy that's still actively running — on a machine that never had the
  collector this whole path is a no-op (the mutex never exists).
- **The raw collector is unaffected** — `ITAssetSync.ps1`/
  `ITAssetSync.exe` still build and work exactly as before via
  `client\build.ps1`; this was only ever about the *combined* installer
  no longer treating it as a second first-class program. An org that
  wants only the collector, with no interest in Endpoint Control at all,
  still gets it standalone the same way as always.
- **`AppVersion` bumped 5.0 → 5.1** for this bundle — no automatic link
  to any other component's own version number (collector, dashboard
  `package.json`, or the service's `.csproj`); bump it by hand on every
  real change to what this installer does.
- **Verified by actually recompiling** (`ISCC.exe` against the edited
  script) — compiled clean, produced
  `client\output\ITAssetSync-Setup-v5.1.exe`. **Still not run**: a real
  install/uninstall pass of *this* version, or the upgrade-over-an-
  existing-install path the new `[InstallDelete]` block specifically
  exists for — confirm both on a disposable/VM machine before relying on
  this, same caveat Phase 5 already carried forward.
- **Unrelated build-environment note, worth remembering for any future
  `npm run dist:win`**: `electron-builder --win --dir` still tries to
  download and extract a macOS code-signing bundle (`winCodeSign`) even
  for a Windows-only, unsigned build, and extracting it fails in this
  sandbox with "Cannot create symbolic link: A required privilege is not
  held by the client" (no `SeCreateSymbolicLinkPrivilege` / Developer
  Mode / admin available here) — confirmed via the local
  `electron-builder` cache showing **hundreds** of failed
  download-and-retry attempts going back months, so this has silently
  never worked in this sandbox on its own before. Neither
  `CSC_IDENTITY_AUTO_DISCOVERY=false` nor
  `--config.win.verifyUpdateCodeSignature=false` avoid the download.
  **Workaround that unblocked this session**: manually extract one of
  the already-downloaded `.7z` copies with `7za.exe x ... -xr!darwin`
  (the actually-needed Windows tooling, `rcedit-x64.exe`/`rcedit-ia32.exe`
  plus the `windows-*`/`openssl-ia32`/`linux`/`appxAssets` folders, is
  unrelated to the two broken `darwin/*` symlinks and extracts cleanly on
  its own) into
  `%LOCALAPPDATA%\electron-builder\Cache\winCodeSign\winCodeSign-2.6.0`
  (the stable, version-named final path electron-builder expects — every
  failed attempt instead extracts to a throwaway random-numbered temp
  folder and never reaches this rename-on-success step) — once that
  directory exists, electron-builder recognizes the cache as already
  populated and skips downloading/extracting again entirely.

**Not yet built:** nothing outstanding from this file's own Endpoint
Control plan — Phases 3, 4, 5, and the per-device status flag are all
done as of this session. Only genuinely open items are the two "not
tested" gaps flagged above (a real install/uninstall pass, and real
different-DPI/real-machine verification of the dashboard's websocket
client) — both need a disposable/VM machine this session didn't have.

### Real user report (2026-09-07): "Process Control" shows "service isn't running" even after Run as Administrator

**Reported by the user**, screenshot attached: enabled the app, went to
Process Control, saw "The ITAssetSyncProcessControl background service
isn't running - reinstall or restart it to use this feature" despite
having run the program elevated (Run as Administrator).

**Not a code bug — confirmed by directly checking this machine**:
`sc.exe query ITAssetSyncProcessControl` returned "the specified service
does not exist as an installed service." **Running `Endpoint Smart
Guard.exe` (even elevated) never installs or starts the
`ITAssetSyncProcessControl` Windows Service** — there is no service-
installation code anywhere in the dashboard's main process (confirmed via
grep: no `sc.exe`/`ServiceController` calls in `src/main`). The service
is registered in exactly one place: `client/installer.iss`'s `[Run]`
section (`sc.exe create`/`description`/`sdset`/`failure`/`failureflag`/
`start`), which only runs as part of the full Inno Setup installer
(`ITAssetSync-Setup-v5.x.exe`). Elevating the dashboard exe by hand
elevates *that process only* — it has no effect on whether the separate
LocalSystem service exists. `ProcessControlService.pollHeartbeat()`
(`processControlService.ts`) correctly reports `'failed'` whenever
`%ProgramData%\ITAssetSync\ProcessControl\heartbeat.json` is missing or
stale, which is exactly what happens when the service was never
installed at all — this is the UI doing its job, not malfunctioning.

**Fix for the user**: either (1) run the actual compiled installer
(`ITAssetSync-Setup-v5.3.exe`, built from `client/installer.iss` — see
its own "Common tasks" build sequence), which registers and starts the
service automatically, or (2) for quick dev/test purposes only, run
`client\process-control-service\install-service.ps1` as Administrator —
it publishes (if needed) and registers+starts the service directly
without going through the full installer.

**Secondary risk found the same day, then fixed on explicit user request
("file size doesn't matter, I want it to install once with everything
included")**: `process-control-service` used to be published with
`--self-contained false`, meaning the target machine had to already have
the .NET 9 Runtime installed or the service would fail to start (same
"service isn't running" symptom, just with the service actually
registered this time) — `installer.iss` never checked for or bundled
that runtime. **Fixed**: `ProcessControlService.csproj` now sets
`<RuntimeIdentifier>win-x64</RuntimeIdentifier>` +
`<SelfContained>true</SelfContained>` as project defaults (so even a
bare `dotnet publish -c Release` with no `-r`/`--self-contained` flags
still produces a self-contained build, not just whatever the command
line happens to say), and every documented publish command
(`install-service.ps1`, `installer.iss`'s own header comment, "Common
tasks" below) was updated from `--self-contained false` to `true`.
Deliberately **not** `PublishTrimmed` — this service uses WMI/
`System.Management` and reflection-adjacent hosting/logging code that
trimming's static analysis can silently break, and the user asked for
reliability over a smaller file, not the reverse. Output folder shape is
unchanged (`bin\Release\net9.0-windows\win-x64\publish\`, just now with
the runtime's own DLLs alongside the app's), so `installer.iss`'s
`Source: "{#MyServiceSourceDir}\*"` needed no path change.

**Tested**: re-published (`dotnet publish -c Release -r win-x64
--self-contained true`) — publish output size confirmed jumped from
~1.2MB (framework-dependent) to real self-contained-sized output
carrying the .NET runtime DLLs (`coreclr.dll`, `System.Private.CoreLib.dll`,
etc. — absent from the old framework-dependent publish, present now); a
fresh `ISCC.exe client\installer.iss` compile succeeded with the larger
service payload folded in. **Not tested**: installing on a genuinely
.NET-runtime-free machine (this dev box already has .NET 9 installed, so
it can't by itself prove the dependency is actually gone) — the file-size
jump is the closest available confirmation this session that a real
runtime got bundled in, not just a config comment.

### Real production bug (2026-08-31): elevated post-install launch broke reopening the dashboard

**Reported by the user, on the real install/uninstall pass the checkpoint
above flagged as still needed**: checked "Launch Endpoint Smart Guard" on
the installer's finish page, the dashboard opened and worked fine. Closed
it (which — by this app's own design — hides it to the tray rather than
quitting; see `main/index.ts`'s `performCloseToTray()`). Double-clicking
the Desktop icon to reopen it afterward did **nothing visible** — no
window, no error — while Task Manager still showed 3 `Endpoint Smart
Guard` processes running.

**Root cause**: `installer.iss` has `PrivilegesRequired=admin` (needed to
register the `ITAssetSyncProcessControl` Windows Service), and every
`[Run]` line — including the `Description: "Launch {#MyDashboardName}"`
post-install line — inherits that elevation by default. So the *first*
launch (right after install) ran the dashboard at **admin/elevated**
integrity level. Every *later* launch (double-clicking the Desktop/Start
Menu shortcut) runs at normal, non-elevated integrity. Electron's
`app.requestSingleInstanceLock()`/`'second-instance'` mechanism uses an
OS-level IPC channel to notify the already-running instance — and
Windows' UIPI (User Interface Privilege Isolation) blocks a
lower-integrity process from reaching a higher-integrity one over that
channel. The result: the new (unprivileged) launch attempt can't
successfully signal the still-running (elevated, hidden-to-tray)
instance, so nothing visibly happens, while the original process — never
actually quit, just hidden — keeps running exactly as Task Manager showed.

**Fixed**: added Inno Setup 6's `runasoriginaluser` flag to the
post-install "Launch" `[Run]` line in **both** `client\installer.iss`
(the bundled installer) and `client\dashboard\installer\installer.iss`
(the standalone dashboard-only installer — same `PrivilegesRequired=admin`
+ same missing flag, same latent bug, fixed as a precaution even though
this session's repro was only against the bundled one). This flag makes
that one line run with the original, non-elevated logged-on user's token
instead of inheriting the installer's elevation — so the first launch
after install has the exact same privilege level as every subsequent
double-click, and the single-instance IPC channel never crosses a UIPI
boundary. The `sc.exe` lines above it are untouched and still need to run
elevated (service registration genuinely requires admin).

**Also fixed while tracing this** (found, not the root cause, but a real
bug in the same file): `main/index.ts`'s `before-quit` handler cleared
`statusPollTimer` but never `idleLockTimer` — the latter's `setInterval`
was created in `app.whenReady()` and had no corresponding
`clearInterval()` anywhere. Electron's `app.quit()` force-terminates the
process regardless (so this wasn't why the process kept running), but
it's a genuine leftover-timer leak worth closing now that it was found —
added `if (idleLockTimer) clearInterval(idleLockTimer)` alongside the
existing `statusPollTimer` clear.

**Not yet tested against a real install**: `npm run typecheck` passes
clean on the `main/index.ts` change; the `.iss` flag change needs a real
recompile + install/uninstall pass (checked "Launch", closed to tray,
double-clicked to reopen) to confirm the fix actually resolves the
symptom — same "no disposable/VM machine this session" limitation as
every other real-install gap already flagged in this section.

### Real production report (2026-08-31, same day): System Info's owner section showed a useless "try again" error

**Reported by the user**, right after the fix above: with a real Api Key
file imported (Central server URL showing correctly in Settings), the
System Info page's hardware card rendered fine (confirming the
2026-08-31 `serverState` split above is working correctly) but the owner
section showed only "Owner information unavailable / Something went
wrong. Please try again." — no actionable information.

**Root cause, by elimination, not by inspecting the live server (no
access to it from this session)**: `getOptions()`/`getAsset()` only have
one realistic failure path once past the network/RSA-authenticity layer
(which would have shown the distinct `serverUnreachable` message instead)
— `legacy.exec_endpoint()`'s own token check, which returns exactly
`{"ok": false, "error": "Unauthorized"}` with no `message` field.
`AssetSyncPage.tsx`'s `resolveErrorMessage()` had no case for that raw
backend error string, so it fell into the generic bucket. The most likely
real-world trigger: the shared Api Key was regenerated (see "Endpoint
Smart Guard device enrollment: 'Generate Api Key'" — regenerating
invalidates the previous value everywhere, immediately, by design) after
this particular device's file was created/imported, or this device
imported a file that was already stale by the time it got here.

**Fixed**: added an explicit `error === 'Unauthorized'` case to
`resolveErrorMessage()` mapping to a new, actionable
`assetSync.errors.unauthorized` string ("this device's Api Key isn't
valid anymore — ask an IT Manager to generate a new one and import the
file again") in both locales, instead of the content-free generic
fallback. This doesn't fix the underlying token mismatch (that's a
config/process issue — regenerate + redistribute the `.itkey`, per
"Endpoint Smart Guard device enrollment"), but it means the next time
this happens the device tells the technician exactly what to do without
needing to escalate to figure out why.

**Verified**: `npm run typecheck` passes clean. Not verified against a
real "Unauthorized" response from a live backend (no access to the
production server or its currently-active Api Key from this session) —
the mapping is derived from reading `legacy.exec_endpoint()`'s source
directly, not from reproducing the error live.

### Status checkpoint (2026-08-26) — architecture pivot, read this first

**Supersedes the plan implied by the 2026-08-19 checkpoint below** (that
checkpoint's own "Done this session" log is still accurate history — only
the forward plan changed, not what already shipped). Session prompted by
the user wanting to stop maintaining two diverging copies of the
install-blocking engine: a separate personal project, **BrokenHart**
(product name "Endpoint Guard" — Electron/React local dashboard +
`.NET` Windows Service), had moved substantially ahead of the minimal
single-file port that was in `client/process-control-service/`. Decisions
below were confirmed explicitly with the user (via clarifying questions,
not assumed):

- **Rules authority flips to local-primary.** Each employee machine's own
  dashboard (see below) is now the source of truth for *that machine's*
  block rules — not the central FastAPI backend. This is a real reversal
  of the model the 2026-08-19 checkpoint was built against (org-wide rules
  set by a Manager in Settings, pushed to every device). The central
  backend's job stays exactly what's already shipped and does **not**
  change: aggregate block alerts to Managers (`fire_block_alert()` →
  `WebNotificationKind.ENDPOINT_BLOCKED`), and serve on-demand log pulls
  (`/endpoint-control` pages). It stops being a rules *source*.
- **A full local admin dashboard installs on every employee machine** —
  not a central-IT-only tool. Password-locked (BrokenHart's existing lock
  screen + recovery-code design), Electron/React, talks to
  `process-control-service` purely through local files under
  `%ProgramData%\ITAssetSync\...` (rules.json / events.jsonl /
  heartbeat.json per subsystem) — no HTTP between the dashboard and the
  service itself.
- **Branding**: BrokenHart / "Endpoint Guard" → ITAssetSync throughout,
  same rename convention already applied to the service
  (`BrokenHartProcessControl` → `ITAssetSyncProcessControl`,
  `%ProgramData%\BrokenHart\` → `%ProgramData%\ITAssetSync\`). Applies
  equally to the not-yet-copied dashboard when that happens.
  **Donate feature is dropped entirely** — BrokenHart's `DonateButton.tsx`/
  `DonateModal.tsx` (support-the-developer QR code + easydonate.app link)
  has no place in this product; don't bring it over when the dashboard is
  copied in.
- **Distribution flips to installer-based.** This **reverses** the
  "ITAssetSync.exe itself is the only distributed artifact — explicit user
  decision (2026-07-30)" note under "Common tasks" below (portable-only,
  copy-to-USB) — that decision predates Endpoint Control existing at all.
  Registering a Windows Service needs admin/UAC at install time regardless
  of anything else, so portable-only stops being viable once this ships.
  `client/installer.iss` (at the time this was written, still
  optional/manual) was planned to become the primary distribution
  method, bundling ITAssetSync.exe + process-control-service + the
  dashboard in one Inno Setup package. **Done now** — see the "Phase 5"
  checkpoint further up this section; the "Common tasks" note has been
  rewritten to match.

**Done this session**: `client/process-control-service/` refreshed from
BrokenHart's current source (`Models.cs`, `Worker.cs`,
`SystemMonitorWorker.cs`, `UsbPolicyWorker.cs`, `Program.cs`,
`ProcessControlService.csproj`, `appsettings*.json`,
`Properties/launchSettings.json`), renamed throughout per the convention
above, confirmed `dotnet build` succeeds and zero `BrokenHart` references
remain outside `bin/`/`obj/`. This brought in real capability the old
single-file port never had:
- **Tamper-resistant trust tiers** in `Worker.cs`'s `Evaluate()`:
  `TrustedFolders`/`HiddenTrustedFolders` (folder-level), plus new
  `AllowedApplications` (admin-added, exact path or install-folder
  prefix) and `ApprovedApplications` (a snapshot of what the Windows
  uninstall registry already reported installed as of the last
  enable/resume — replaces trusting *any* pre-existing file by mtime,
  which the old design did). `ApprovedComponent` adds a size/mtime
  fingerprint check per discovered `.exe` inside an approved app's
  folder, so swapping an approved binary's *contents* at the same
  trusted path is still caught.
- **Real Win32 path resolution** (`QueryFullProcessImageName` via
  P/Invoke, 2 quick attempts) as the primary lookup, with the old
  WMI-based `Win32_Process` query kept only as a fallback — fixes a real
  production bug where 32-bit installers (K-Lite, Advanced IP Scanner)
  ran to completion because the WMI-only lookup lost the race against a
  self-extracting stub that hands off to a child process fast.
  Evaluation now also runs on `Task.Run` off the WMI event-delivery
  thread (a slow/failed lookup for one process used to backlog and
  starve every process-start event behind it) and kills the entire
  process tree (`Kill(entireProcessTree: true)`), with a
  `_recentlyBlockedPids` short-window cache so a child spawned by an
  already-blocked parent gets killed too even if the child's own
  path/command-line looks trusted in isolation.
- `SystemMonitorWorker` (suspend/resume + network-availability →
  `Monitoring\events.jsonl`) and `UsbPolicyWorker` (removable-storage
  Group-Policy-equivalent registry enforcement, allow/read-only/block/
  whitelist modes → `UsbControl\policy.json`/`heartbeat.json`) are new
  `BackgroundService`s, both registered in `Program.cs` alongside the
  existing `Worker`.
- A `debug.log` diagnostic (`DebugLog()` in `Worker.cs`) writes every
  block-evaluation decision to a plain-text file under the same
  ProcessControl ProgramData folder — marked `// TEMPORARY` upstream in
  BrokenHart, kept as-is since it's still useful and low-cost; don't
  strip it out without checking whether it's still earning its keep.

**Phase 2 — dashboard brought in + rebranded (done, separate session same
day).** `BrokenHart/dashboard` (Electron + React, electron-vite +
electron-builder) copied into `client/dashboard/` — `node_modules/`,
`dist/`, `out/` excluded and gitignored, everything else copied verbatim
except the specific touchpoints below. `npm install`, `npm run typecheck`,
and `npm run build` all pass clean; a full grep of `client/dashboard/` for
`BrokenHart`, `Endpoint Guard`, and `easydonate` returns nothing outside
`node_modules/`. `npm run dist:win` (electron-builder's own `--dir`
packaging step) fails in this dev sandbox on an unrelated, pre-existing
electron-builder quirk — it always tries to download+extract a macOS
code-signing bundle (`winCodeSign`) regardless of Windows-only targets,
and extracting it needs `SeCreateSymbolicLinkPrivilege` (Developer Mode or
admin) this shell doesn't have. BrokenHart's own CLAUDE.md already
documented electron-builder "frequently fails in the dev sandbox" for the
same reason — not a regression from this rename, and not something to fix
by editing project config.

- **Two-tier naming, a new decision this round** (confirmed with the
  user): the dashboard's **technical identity** — `package.json`
  name/author, `electron-builder.yml` `appId`/`productName`, the installer
  `AppId` GUID (freshly regenerated, never reuse BrokenHart's — it
  identifies a specific product to Windows' installer registry),
  `MyAppExeName`, `OutputBaseFilename`, `RunOnceId`s, and the
  uninstall-verify temp-file prefix — is fixed at **"Endpoint Smart
  Guard"** (`app.bitsoft.endpointsmartguard`, publisher `Bitsoft`) and can
  only change via a real reinstall on every machine. Separately, the
  **in-app displayed name** (window title, tray tooltip/menu, sidebar
  branding text, the lock-screen "`<name>` is locked" headline) is a
  **new, runtime-editable setting** — `src/main/appSettings.ts`
  (`AppSettingsService`, a plain JSON file under `app.getPath('userData')`,
  same tier as `lockManager.ts`'s state file, not `%ProgramData%\...` since
  it's a per-user cosmetic preference, not a contract with the Windows
  Service) — defaulting to `"Touch Me If You Can"`, editable any time from
  a new "ชื่อที่แสดง" field on `SettingsPage.tsx` with no reinstall needed.
  New IPC (`appSettings:get-display-name`/`set-display-name`, push event
  `appSettings:display-name-changed`) and a `useDisplayName()` renderer
  hook (`src/renderer/src/hooks/useDisplayName.ts`) wire the 4 render
  sites live. Long names ellipsis-truncate (Tailwind's `truncate` +
  `min-w-0` on the flex parent, a native `title=` attribute for the hover
  tooltip) rather than marquee/scroll — explicitly rejected as jank-prone,
  an accessibility problem, and resize-bug-prone.
- **ProgramData namespace stays `ITAssetSync`, unchanged** — the three
  files that share `%ProgramData%\...\{ProcessControl,Monitoring,
  UsbControl}\` with the Windows Service (`processControlService.ts`,
  `usbControlService.ts`, `systemMonitorRelay.ts`) keep the Phase 1 rename
  (`'BrokenHart'` → `'ITAssetSync'`) — this is the shared IPC contract
  with `client/process-control-service/`, not the dashboard's own product
  name, and must always match it regardless of what "Endpoint Smart
  Guard"/the display name are set to.
- **Donate feature removed**: `DonateButton.tsx`/`DonateModal.tsx` and the
  QR asset deleted outright; their 2 usages (`Topbar.tsx`,
  `SettingsPage.tsx`) removed; the `donate.*` i18n key block and
  `topbar.donate` dropped from both `en.json`/`th.json`. `SettingsPage.tsx`
  now ends with the new Displayed Name card in the space Donate used to
  occupy.
- Other renames along the way: `en.json`/`th.json`'s
  `usbControl.status.failed`/`processControl.status.failed` error strings
  (mention the Windows Service by name) → `ITAssetSyncProcessControl`;
  default export filenames in `main/index.ts`
  (`endpoint-guard-recovery-code.egrec` → `endpoint-smart-guard-recovery-
  code.esgrec`, `endpoint-guard-logs.*` → `endpoint-smart-guard-logs.*`,
  `endpoint-guard-approved-catalog.json` → `endpoint-smart-guard-approved-
  catalog.json`); `i18n/index.ts`'s `LANGUAGE_STORAGE_KEY` → the
  dashboard's own `'endpointsmartguard.language'`; the internal PowerShell-
  embedded C# helper class in `appUsageTracker.ts` → generic
  `AppForegroundWindow` (purely cosmetic, no external contract depends on
  the name); a handful of `processControlService.ts` prose comments that
  said "Endpoint Guard" reworded to "the dashboard" so they don't go stale
  again if the display name changes.
- **Not visually verified** — this session has no GUI display to launch
  `npm run dev` against and screenshot. `typecheck`/`build` passing
  confirms every import/JSX/module boundary resolves and the app bundles;
  it does not confirm the title/tray/sidebar actually render the display
  name correctly, that the Settings save round-trips, or that ellipsis
  truncation looks right in practice — do that on a real machine before
  considering Phase 2 fully done, not just code-complete.

**Phase 3, first attempt — SUPERSEDED, needs to be reverted next session.**
Built the same day as the write-up below, then reconsidered a few hours
later in a follow-up conversation: the user was worried that a LocalSystem
Windows Service silently making an outbound HTTP call every 30 seconds,
forever, is exactly the traffic *pattern* antivirus/EDR heuristics flag as
malware C2 beaconing — regardless of the payload being completely benign.
This is the same category of concern `Worker.cs`'s own top comment already
raises about looking like normal software rather than something suspicious
(there: avoiding a hidden elevated PowerShell process; here: avoiding
periodic unexplained outbound connections from a SYSTEM-privileged
service). The write-up immediately below is kept as an accurate record of
what was built and why at the time, but **do not treat it as current** —
see "Phase 3, redesigned" further below for the direction to actually
build next, and don't just re-enable this polling code as-is.

**Phase 3, first attempt (superseded) — device-to-backend networking.**
New `client/process-control-service/EndpointNetworkWorker.cs`, a
fourth `BackgroundService` registered alongside `Worker`/`UsbPolicyWorker`/
`SystemMonitorWorker` in `Program.cs` — deliberately **not** added as HTTP
calls inside `Worker.cs` itself, so a slow/unreachable backend can never
add latency to (or backlog) the latency-sensitive block-evaluation path
there. Coordination between the two workers is file-based, same as the
dashboard's existing coordination with `Worker.cs`: `EndpointNetworkWorker`
tails `ProcessControl\events.jsonl` for new blocked-process events rather
than `Worker.cs` calling out to it directly.

- **Config**: `Endpoint:ApiBaseUrl`/`Endpoint:ApiToken`, read via
  `IConfiguration` (ASP.NET Core's standard config system — `appsettings.
  json` + environment-specific overrides, already available for free since
  this is a `Host.CreateApplicationBuilder` app). The tracked
  `appsettings.json`/`appsettings.Development.json` ship both empty;
  real values belong in a new **`appsettings.Production.json`** (gitignored,
  same treatment as `client/config.json` — filled in on the build machine
  before `dotnet publish`, matches the Windows Service's actual default
  `DOTNET_ENVIRONMENT` once installed). Empty is a valid "not configured
  yet" state — the worker logs one warning and skips all network calls
  rather than crashing, so ProcessControl/UsbControl/SystemMonitor keep
  working locally on a machine whose networking hasn't been configured yet.
- **Auth**: `?token=<ApiToken>` query param on every request — the
  Phase A/legacy static-secret path (see "Authentication model"), not
  Bearer — a headless service has no user session to hold a JWT for.
- **Device identity**: `Win32_BIOS.SerialNumber` via WMI, queried lazily
  and cached (same "WMI might not be ready yet at boot, retry" shape as
  `Worker.cs`'s `TryStartWatcher()`) — the same `Asset.serial_number` key
  the PowerShell collector already upserts on, no new device-identity
  scheme introduced.
- **Alerts**: every 30s, reads any new lines appended to `ProcessControl\
  events.jsonl` since a persisted line-count cursor
  (`ProcessControl\alert-cursor.txt`) and `POST`s each to
  `/api/endpoint/alert`. Stops at the first failure in a batch and leaves
  the cursor unmoved, so a network blip retries the same events next
  cycle rather than dropping them.
- **`GET /api/endpoint/rules?serial=`** is polled purely for its heartbeat
  side effect (`touch_device_status` — the online/offline badge on
  `/endpoint-control`) and its `pendingExport` field — its `rules` field
  is deserialized (to keep the JSON parseable) but never read or enforced,
  since rules are local-primary now (this machine's own `rules.json`,
  edited via the dashboard, is the enforcement source of truth — see
  above). **Don't wire this worker up to enforce whatever `rules` returns.**
- **Log export**: on a `pendingExport`, builds a two-section CSV —
  `ProcessControl\events.jsonl` (blocked installs) first, then a
  blank-line-separated `## System Events` appendix from `Monitoring\
  events.jsonl` (suspend/resume/network, for context on whether the
  machine was even online during the requested range) — filtered to the
  requested `dateFrom`/`dateTo`, compared in **UTC** (no per-device
  timezone concept exists anywhere in this feature yet). `POST`s the
  result to `/api/endpoint/log-upload`; a CSV-build failure still reports
  an `error` back rather than leaving the export stuck pending forever.
  Tracks the last-uploaded export id in memory only (not persisted) — a
  service restart before the next `pendingExport` poll would re-upload
  once, harmless since the server just overwrites the same row.
- `dotnet build` confirmed clean (0 warnings/errors); a full grep for
  `BrokenHart` across `client/process-control-service/` still returns
  nothing outside `bin/`/`obj/`.
- **Not tested against a real backend** — no real `ApiBaseUrl`/`ApiToken`
  were configured or exercised this session (would need a live FastAPI
  instance + a real `Asset.serial_number` row to test against). Confirm
  the full round trip (block → alert appears on `/endpoint-control`;
  request a log export → CSV shows up) on a real deployment before
  relying on this.

**Phase 3, redesigned (design only — nothing built yet, read this before
touching any of Phase 3's code).** Reached after several rounds of
back-and-forth with the user clarifying what "pull activity logs" and
"send block/install data" should actually mean in practice. Three
requirements came out of that conversation, and they don't all fit the
polling design above at once:

1. **No continuous/real-time background network traffic from the
   machine at all** — the AV-suspicion concern above. Ruled out: any
   fixed-interval poll loop, however infrequent, if it's the *only*
   mechanism (the user was offered a slower-poll compromise — e.g. once
   every few minutes instead of every 30s — and explicitly turned it
   down in favor of the option below once the tradeoff was explained).
2. **Clicking "refresh" on `/endpoint-control` (the device list) should
   show which machines are online *right now*, not a stale
   last-poll timestamp** — and clicking into one specific device's
   detail page to request a log pull should feel close to instant, not
   "queued for whenever the device next happens to check in."
3. **Block/install reporting should not be a live stream of every
   single blocked attempt.** Instead: report once when Process Control
   is turned on ("lock" — confirmed with the user this means *enabling
   Process Control itself*, i.e. `processControl:enable`/the padlock
   icon — **not** the dashboard's own password Lock Now/Logout screen,
   a separate and unrelated concept in this codebase), then report again
   only once a full **disable-or-pause → [programs get installed while
   unprotected] → re-enable** cycle completes. The payload for that
   second report should be the **Pause Review diff** — the dashboard
   already computes exactly this (`processControlService.ts`'s
   `pauseSnapshot`/`checkPauseReview()`/`PauseReviewResult`, rendered in
   `PauseReviewModal.tsx` today purely for the local admin's own
   information) — added/removed installed programs across that window,
   not a raw list of every blocked-process event in between.

**Requirements 1 and 2 together only work with a persistent-but-quiet
connection, not polling — confirmed explicitly with the user after
walking through why:** a plain request/response HTTP call (however
infrequent) can only ever be *device-initiated* — a corporate employee
machine sits behind NAT/a firewall with no way for the FastAPI backend to
"call in" to it on demand, the same reason a phone with no number can't
receive incoming calls. The only way to get "the server can ask a specific
device something the instant an admin clicks a button" without the device
having to poll frequently is a connection the device opens **once** and
leaves sitting open (a WebSocket): near-silent while idle (occasional tiny
protocol-level keepalive pings only — the same pattern a browser tab with
a live chat widget, or Slack's desktop app, already uses everywhere
without tripping AV), but the server can push a message down it and get a
reply immediately whenever something actually needs to happen. The user
picked this over the simpler polling fallback once this was explained.

**This moves the persistent connection into the Electron dashboard
(`client/dashboard/`), not `client/process-control-service/` — a real
design decision with concrete reasons, not an arbitrary choice:**
- `PauseReviewResult` (requirement 3's actual payload) is computed
  **only** in the dashboard's `processControlService.ts` today — the
  Windows Service (`Worker.cs`) has no equivalent snapshot/diff logic at
  all and would have to duplicate it in C# for no reason.
- The dashboard's own `LogStore`/`MonitoringService`
  (`src/main/monitoring/logStore.ts`, `logExporter.ts`) already track
  the richer activity-log categories a Manager actually wants
  (app-session usage, files opened, USB device connect/disconnect,
  system events) — `LogsPage.tsx`'s own category list. The .NET
  service's plain `events.jsonl` files only ever covered blocked-installs
  and suspend/resume/network — noticeably thinner.
- A normal user-mode Electron app (runs only while someone is logged in,
  no elevated/SYSTEM privilege) holding one persistent outbound
  connection is a *smaller* AV red flag than the same pattern coming from
  a LocalSystem-privileged background service — the exact class of
  concern that started this redesign in the first place.
- **Consequence: `client/process-control-service/EndpointNetworkWorker.cs`
  and its `Program.cs`/`ProcessControlService.csproj`/
  `appsettings.json`/`appsettings.Development.json` wiring (the "Phase 3,
  first attempt" write-up above) need to be reverted** — the .NET service
  goes back to zero network code, exactly local enforcement
  (`Worker.cs`/`UsbPolicyWorker.cs`/`SystemMonitorWorker.cs`/`Models.cs`)
  the way Phase 1 left it. Do this cleanup **first**, before adding the
  dashboard-side client, so there's no dead/confusing duplicate
  networking code sitting in two places at once.

**Concrete shape agreed on so far** (still design, not implemented):
- **Backend**: a new `@router.websocket(...)` route in
  `routers/endpoint.py`, something like `/api/endpoint/ws`. Device
  connects with `?serial=...&token=...` on the handshake (WebSocket
  handshakes carry query params like any HTTP request) — same
  static-secret check as `require_device_auth()`, adapted to
  `websocket.close(code=...)` instead of raising `HTTPException` on a
  bad token. **Confirmed safe to use a plain in-process Python dict**
  (`{serial: WebSocket}`) as the connection registry, not
  Redis/pub-sub — `platform/backend/Dockerfile`'s `CMD` runs bare
  `uvicorn app.main:app` with no `--workers` flag, i.e. always exactly
  one process, so in-memory state can't get split across workers that
  can't see each other.
- **Online/offline becomes "is this serial currently in the connection
  registry," not `EndpointDeviceStatus.last_seen_at`/`ONLINE_THRESHOLD`**
  — accurate the instant `/endpoint-control`'s list page renders, no
  extra round-trip needed for the "refresh" click at all (loading the
  page already reflects live registry state). Open question for next
  session: retire `EndpointDeviceStatus`/`touch_device_status`/
  `is_online()` outright, or keep the table as a passive last-seen audit
  trail alongside the new live check — not decided yet.
- **On connect**, look up any PENDING `EndpointLogExport` for that
  asset (`endpoint_control.pending_export_for_asset()`, already exists)
  and immediately push an `export_request` message if one exists — this
  is what makes "catch up after being offline" work with *no* poll loop
  anywhere: a device that was asleep/offline when a Manager requested an
  export just picks it up the moment it reconnects on its own.
- **`settings_endpoint_request_export()` in `web.py` becomes `async
  def`** (FastAPI supports async and sync route handlers side by side
  freely — this is the only route in the whole app that would be async;
  its existing `db: Session = Depends(get_db)` sync dependency keeps
  working unchanged, FastAPI runs sync dependencies in a threadpool
  automatically even under an async route). Being async lets it directly
  `await` the connected device's reply via an `asyncio.Event`/`Future`
  living on the *same* event loop as the WebSocket handler — no
  cross-thread `run_coroutine_threadsafe` scheduling needed, since both
  sides are native coroutines here. Bounded timeout (e.g. 10-15s); on
  timeout (device not currently connected, or slow), fall back to
  today's behavior — leave the export PENDING, picked up automatically
  next time that device connects.
- **Message protocol** (plain JSON frames over the socket, not decided
  in full detail yet, rough shape so far):
  - Server → device: `{"type": "export_request", "exportId": <int>,
    "dateFrom": "...", "dateTo": "..."}`.
  - Device → server (reply): `{"type": "export_result", "exportId":
    <int>, "csv": "..."}` or `{..., "error": "..."}` — same
    `complete_export()`/`fail_export()` handling `routers/endpoint.py`'s
    old `POST /api/endpoint/log-upload` already had; whether the new
    WebSocket path reuses that HTTP route's logic as a plain function
    call or the HTTP route gets retired outright isn't decided yet.
  - Device → server (pushed anytime, unsolicited): something like
    `{"type": "install_activity", "addedApps": [...], "removedApps":
    [...]}` for requirement 3 above. **`endpoint_control.py` needs a new
    function for this** — `fire_block_alert()`'s existing shape is
    "one specific blocked process," not "a diff list of what changed";
    don't try to force this payload through the existing function
    unchanged.
- **Dashboard-side**: a new main-process module (no name decided yet,
  e.g. `src/main/endpointBridge.ts`) holding a persistent WebSocket
  client (Node's `ws` package — not a dependency yet, needs adding) with
  reconnect-with-backoff. Device identity: reuse
  `systemInfoService.ts`'s existing `getHardwareInfo().serialNumber`
  (already queries `Win32_BIOS.SerialNumber` via PowerShell) — no new
  WMI call needed, don't reinvent this. Sends the `install_activity`
  push from wherever `processControlService.ts`'s pause→resume
  transition already fires today. Replies to `export_request` by
  querying `LogStore`/`eventsToCsv()` across the requested date range
  and all categories, not just process-blocked events.
- **Open, unresolved for next session** (don't assume any of these are
  decided): exact reconnect/backoff timing and keepalive-ping interval
  for the dashboard's WebSocket client; where the dashboard's own
  `ApiBaseUrl`/`ApiToken` config lives (baked at build/install time like
  `client/config.json`, or a runtime-configured file under
  `app.getPath('userData')` — not chosen yet); the exact
  `fire_install_activity_alert()`-equivalent function's signature and
  notification wording in `endpoint_control.py`; whether the WebSocket
  endpoint needs any rate-limiting/abuse protection against a
  misbehaving or compromised device sending excessive messages.

**Phase 3, redesigned — UI/UX for the two `/endpoint-control` pages
(confirmed with the user, still not built).** Prompted by the user asking
how other RMM/EDR tools (TeamViewer, AnyDesk, ConnectWise, CrowdStrike,
SentinelOne, etc.) solve this — confirmed they all use the same
persistent-agent-connection model as the WebSocket design above (an
agent's "online" status is purely "is its connection currently registered
with the broker," never the server dialing back into the device), so this
design isn't a novel guess, it matches real precedent. Also confirmed no
extra tool/library is needed beyond FastAPI/Starlette's built-in WebSocket
support — a message broker (Redis/NATS pub-sub) would only become
necessary if the backend ever ran as more than one process/instance,
which it doesn't today (see the single-`uvicorn`-process note above).

- **`/endpoint-control` (device list) needs no loading/progress UI at
  all.** Since "online" is just an in-memory registry lookup (no per-device
  round trip), the page renders close to instantly on a plain reload — a
  simple "รีเฟรช" link/button is enough, don't build a progress bar for
  this page, it would be solving a delay that doesn't exist under this
  design.
- **`/endpoint-control/{asset_id}`'s "ขอดึงข้อมูล" (request export) button
  is where a progress indicator actually earns its place** — this is the
  one action that genuinely waits on a live device reply (up to the
  10-15s timeout mentioned above). Confirmed design: a percentage progress
  bar that fills as the request is in flight.
- **Must not block navigation while waiting** — this app is server-rendered
  Jinja + plain `<form>` POSTs everywhere else, but a normal form POST
  freezes the tab until the response comes back, which would prevent
  "leave this page while it's still loading" entirely. The request-export
  action needs to become **JavaScript-driven (`fetch`) instead of a normal
  form submit**: fire the request in the background, poll a small
  status/progress signal every 1-2s to animate the bar, and let the admin
  navigate to any other page immediately — when they come back to this
  device's detail page later, the completed (or still-pending) export
  just shows up in the existing exports history table as normal, no need
  to keep watching the bar to completion. Exact polling endpoint/shape
  not designed yet — likely a lightweight status check keyed by
  `exportId`, separate from the full page render.
- **Multiple Managers using this concurrently needs no extra work** —
  already covered by the existing per-`exportId` design: two Managers
  requesting a pull from the same device at the same moment each get
  their own `EndpointLogExport` row and their own awaited reply matched
  by `exportId`, so they can never cross-deliver to the wrong request.

**Not yet built** (fully superseded by the 2026-08-29 checkpoints above —
Phase 3, Phase 4, Phase 5, and the per-device status flag are all done
now, kept here only as history of what this list originally said):
- **Phase 4 — simplify the central Settings → Endpoint Control tab.**
  Drop the block-rule editor fields (`blockedExtensions`/`trustedFolders`/
  `blockedFilenames`/`commandPatterns` — currently editable via
  `settings_endpoint_rules_save()`) since they're no longer authoritative
  anywhere once Phase 3 ships. Keep only `notifyEnabled` + export TTL,
  which stay genuine central concerns (whether Managers get pinged, how
  long a pulled log sticks around).
- **Phase 5 — installer.** Extend `client/installer.iss` (borrowing
  BrokenHart's own `dashboard/installer/installer.iss` service-
  registration pattern — `sc.exe create` + the same ACL-hardening `sdset`
  this repo's `install-service.ps1` already uses) to bundle
  ITAssetSync.exe + process-control-service + the rebranded dashboard
  into one Inno Setup package, and promote it from optional/manual to
  the primary distribution method. Update the "Common tasks" portable-
  only note (and its "Things to NOT do" entry) once this actually ships.
- A per-device enforcement-enabled flag for pilot-vs-fleet rollout
  control — unaffected by this pivot, still not built.

### Status checkpoint (2026-08-19) — read this first when resuming

**Not committed yet** — everything below is uncommitted working-tree
changes (`git status`: `.gitignore`, `CLAUDE.md`, `platform/backend/app/main.py`,
`models.py`, `routers/web.py`, `templates/base.html`, `templates/settings.html`
modified; `client/process-control-service/`, `app/endpoint_control.py`,
`app/routers/endpoint.py`, `templates/endpoint_control_list.html`,
`templates/endpoint_control_detail.html` new). Review the diff before
committing — nothing has been split into logical commits yet.

**Done this session, in order** (each step end-to-end tested via
`fastapi.testclient.TestClient` against a real temp SQLite DB — not just
import-checked; two real missing-`db.commit()` bugs were caught this way,
see below):
1. Copied BrokenHart's `process-control-service` (.NET Worker Service —
   WMI `Win32_ProcessStartTrace` install blocking) into
   `client/process-control-service/`, renamed to `ITAssetSyncProcessControl`.
   Builds clean (`dotnet build`). **Still has zero network code** — see
   "Not yet built" below.
2. Backend foundation: `app/endpoint_control.py` (rules/alerts/exports
   logic), `app/routers/endpoint.py` (device-facing `/api/endpoint/*`,
   real 401s not `/exec`'s `{"ok":false}`/200 quirk), `EndpointLogExport`
   + `EndpointDeviceStatus` tables, `WebNotificationKind.ENDPOINT_BLOCKED`,
   a Settings → Endpoint Control tab.
3. Per user request: split the device browser out of the Settings tab
   into its own page (`/endpoint-control` list + `/endpoint-control/{id}`
   detail, own sidebar nav item, card-per-device with online/offline);
   added the `notifyEnabled` rule (separate on/off from enforcement,
   default `True`) gating whether a block actually pings the bell/Telegram;
   added `EndpointDeviceStatus`-based best-effort online tracking, stamped
   on every `/api/endpoint/rules` poll.

**Two real bugs found and fixed by testing, not by code review** — both
the same root cause: several `runtime_config`/`assignment` helpers
(`set_value()`, `web_notify()`) deliberately only `db.add()`/mutate and
leave committing to the caller (so multi-field saves can batch into one
transaction) — easy to forget when writing a new route against them:
1. `settings_endpoint_rules_save()` / `settings_endpoint_export_ttl_save()`
   called `endpoint_control.set_rules()`/`set_export_ttl_hours()` (which
   call `runtime_config.set_value()`) with no `db.commit()` after — every
   save would have silently no-op'd in production while flashing "saved
   successfully". Fixed by adding `db.commit()` in both routes.
2. `routers/endpoint.py`'s `post_alert()` called
   `endpoint_control.fire_block_alert()` (which calls `web_notify()`,
   itself just `db.add()`) with no `db.commit()` after — a real blocked-install
   event would never have actually produced a bell/Telegram notification.
   Masked in initial testing because the *disabled*-notify path (an early
   `return` with nothing added) happened to still "pass"; only caught once
   a test exercised the *enabled* path too. Fixed by adding `db.commit()`.
   **Lesson for any future new route against these helpers: always test
   both the enabled and disabled paths, and re-read this pattern before
   assuming a helper committed for you.**

**Not yet built** (superseded by the 2026-08-26 checkpoint above — that
one's Phase 3/Phase 5 replace the two networking/installer bullets below;
kept here only as history of what this list originally said):
- Networking `client/process-control-service/Worker.cs` — still zero
  `HttpClient`/network code. Needs the poll loop against
  `/api/endpoint/rules`, alert posting, log upload.
- Extending `client/installer.iss`/`build.ps1` to publish + register the
  service alongside `ITAssetSync.exe` (first admin/UAC prompt this
  installer will ever need).
- A per-device enforcement-enabled flag for real pilot-vs-fleet rollout.

**Next actionable step tomorrow**: decide whether to commit what's here
first (recommended — it's a complete, tested slice on its own) before
starting the Worker.cs networking work, which is the next-riskiest piece
per the risk list below.

**Two surfaces, both supervisor-only** (`require_supervisor()`, same gate
as AI Mode / Backup & Restore, plus enforced again at the middleware level
via `AuthGuardMiddleware.SUPERVISOR_PREFIXES`):
- **`/endpoint-control`** (own sidebar nav item, own icon — not a Settings
  tab) — the device browser: one card per synced machine (icon by
  `asset_type`, owner, online/offline badge), click through to
  **`/endpoint-control/{asset_id}`** for that device's recent block alerts
  and the log-pull form/export list. A card-grid-with-drill-in-detail UI
  doesn't fit a Bootstrap tab pane, which is why this is its own page and
  not folded into Settings.
- **Settings → Endpoint Control tab** — only org-wide *config* now: the
  block-rule editor, the "แจ้งเตือนกระดิ่ง + Telegram เมื่อมีการบล็อก" toggle,
  and the export TTL. Links out to `/endpoint-control` for the operational
  device view. (Earlier version of this feature put the device
  picker + export table directly in this tab — moved out once the device
  browser was built; don't move it back.)

Lets a Manager block risky program installs on employee machines and pull
each machine's detailed activity log on demand. The install-blocking
*enforcement* piece (a Windows Service that
actually watches `Win32_ProcessStartTrace` and kills matching processes) was
ported from an earlier local-only prototype (`client/process-control-service/`)
that has zero network code yet — **only the server side described below is
built and wired up so far.** Networking that service (polling
`/api/endpoint/rules`, POSTing to `/api/endpoint/alert` and
`/api/endpoint/log-upload`) and extending `client/installer.iss` to install
it alongside `ITAssetSync.exe` are separate, not-yet-done follow-up work.

**Three data tiers, deliberately not one** (this is the actual design, not
an implementation detail to simplify away):
1. Asset/AV/owner data — unchanged, still goes through `/exec`.
2. **Alerts** (a blocked install just happened) — small, sent immediately,
   permanent. `WebNotificationKind.ENDPOINT_BLOCKED` +
   `endpoint_control.fire_block_alert()` reuses the existing
   `web_notify()`/bell infra — but only fans out to `UserRole.SUPERVISOR`
   accounts, not every admin (`eligible_admins()`-style query would be
   wrong here — this is the one notification kind that's Manager-only by
   design, matching "who can see monitoring data"). **Gated on its own
   `rules["notifyEnabled"]` flag** (default `True`), independent of
   `rules["enabled"]` (enforcement) — a Manager can want enforcement
   without a notification for every single block, or vice versa; don't
   collapse these into one flag. The bell always fires when
   `notifyEnabled` is on; the Telegram mirror on top of that still follows
   each recipient's own existing "รับแจ้งเตือน Telegram" toggle
   (`User.notify_telegram`, via `web_notify()`'s existing per-user mirror)
   — there's no separate Telegram-specific switch for this notification
   kind, same as every other kind that goes through `web_notify()`.
3. **Activity logs** — pulled on demand only, never continuously synced.
   A Manager picks a device + date range on `/endpoint-control/{asset_id}`
   (`POST /settings/endpoint/request-export`, with a `back` field so it
   redirects to wherever it was submitted from — the device detail page
   normally, still `/settings?tab=endpoint` if ever posted from there) →
   a pending `EndpointLogExport` row is created → the device's poll loop
   (once built) sees it via `GET /api/endpoint/rules?serial=...`'s
   `pendingExport` field and uploads the **full requested range fresh,
   every time** (never an incremental diff against a last-synced cursor —
   this was an explicit product decision) via `POST /api/endpoint/log-upload`.

**Online/offline status (best effort)** — `EndpointDeviceStatus` (one row
per asset, `last_seen_at`) is stamped by `endpoint_control.touch_device_status()`
every time `GET /api/endpoint/rules` is polled; `endpoint_control.is_online()`
just checks that timestamp is within `ONLINE_THRESHOLD` (5 minutes). A
brand-new table rather than a column on `Asset`, same "no `ALTER TABLE` on
an existing deployment" reasoning as `EndpointLogExport`. **This will show
every device as offline/unknown until the service is actually
network-enabled** (see "Not yet built" below) — an explicitly accepted
"best effort, fine if it can't report" outcome per the user's own request,
not a bug to chase before that's done.

**Device auth is Bearer-or-legacy-token, same precedence as `/exec`**
(`routers/endpoint.py`'s `require_device_auth()` mirrors
`legacy.exec_endpoint`'s check) — but **raises a real 401**, unlike `/exec`,
which returns `{"ok": false}` with HTTP **200** (a documented,
`/exec`-specific historical quirk from matching the old Apps Script
contract — new endpoints must not copy that shape forward). A device
identifies itself by `Asset.serial_number` in a `?serial=` query param —
no new device-identity scheme; this is the same key the PowerShell collector
already upserts on.

**Log-export storage: a DB blob + `expires_at`, never a file on disk.**
`EndpointLogExport.csv_data` is `_BigBinary`, same reasoning as
`User.signature`/`Branding.logo` — the `app` container has no persistent
volume, so anything written to its filesystem is lost on the next
`docker compose up -d --build app`. `endpoint_control.complete_export()`
sets `expires_at` (from the configurable `endpoint_export_ttl_hours`
setting, default 48h); `endpoint_control.cleanup_expired_exports()` deletes
rows past that, called from the existing daily `_warranty_checker_loop` in
`main.py` (own try/except, same "must not poison the shared `db` session"
reasoning as the auto-purge block right above it in that same function) —
that loop only runs once/24h, so an export can in the worst case linger a
few hours past its nominal TTL; judged acceptable for a disposable,
re-fetchable-on-demand export rather than justifying a second thread. A
manager re-requesting after expiry just triggers a fresh pull — this table
is a cache, not a source of truth (that stays on the device, bounded by its
own local retention, same as before this feature existed).

**CSV values go through the same control-character stripping as
`_xlsx_safe()`** (`endpoint_control._csv_safe()`, a local copy of the same
`ILLEGAL_CHARACTERS_RE` regex, kept local rather than importing web.py's
private helper so this module's only import direction is *into* web.py,
not the reverse) — window-title/process-path text from WMI is exactly the
kind of freeform data that caused a real `IllegalCharacterError` production
bug in the assets Excel export once already; same risk here.

**Block rules live in the `Setting` key/value table**
(`endpoint_control.KEY_RULES`, JSON-encoded), not a new table — reuses
`runtime_config.get_value()`/`set_value()`'s existing pattern rather than
inventing a second config mechanism. **`enabled` defaults to `False`** —
pilot machines opt in explicitly, this must never default to on the moment
a device is installed. The Settings tab's rule editor doesn't expose
`blockedExtensions` yet (stays at the `.exe`/`.msi` default) — a deliberate
first-pass scope cut, not an oversight.

**No DB migration needed for a fresh environment** — `endpoint_log_exports`
and `endpoint_device_status` are both plain new tables,
`Base.metadata.create_all()` creates them automatically on next app boot,
same as `login_qr_tokens`/`print_templates` before them.

**Migration IS needed on a deployment that already has `endpoint_device_status`
from before the per-device enforcement-status column was added** (see the
"read-only status reporting" checkpoint under this file's Endpoint Control
section) — `create_all()` only creates missing *tables*, never adds a
missing *column* to one that already exists:
```bash
docker compose exec db psql -U itasset -d itasset -c "
ALTER TABLE endpoint_device_status ADD COLUMN IF NOT EXISTS process_control_enabled BOOLEAN;
"
```

**Not yet built** (see the integration plan; do this only as deliberate,
separately-scoped follow-up, not folded into an unrelated change):
- Networking `client/process-control-service/Worker.cs` — it currently has
  zero HTTP client code. Needs an `HttpClient` poll loop hitting
  `/api/endpoint/rules`, alert posting on block, and log upload once a
  `pendingExport` appears. Decide fail-open (keep enforcing off the
  last-known-good local `rules.json`) vs. fail-closed before writing this.
- Extending `client/installer.iss`/`build.ps1` to `dotnet publish` and
  register the service (via `sc.exe`, mirroring the ACL hardening in
  `client/process-control-service/install-service.ps1`) alongside
  `ITAssetSync.exe` — this will be the first time this installer needs an
  admin/UAC prompt.
- A per-device enforcement-enabled flag for real pilot-vs-fleet rollout
  control (today's `enabled` flag in rules is org-wide, not per-asset).
