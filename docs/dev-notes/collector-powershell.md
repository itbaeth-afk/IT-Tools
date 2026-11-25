# PowerShell collector (ITAssetSync.ps1)

> Split out of `CLAUDE.md` on 2026-10-23, content unchanged. A quoted
> section name like "see X" refers to a `## X` heading in one of the
> files in this folder; find it with `grep -rn "## X" docs/dev-notes`.

## PowerShell quirks (collector)

- Source file is **UTF-8 with BOM** — required for PS 5.1 to read the
  Thai strings correctly (cp874 mojibake otherwise).
- **`$PSCommandPath` is empty for a ps2exe-compiled `.exe`** — it's only
  set when running the raw `.ps1`. Anything that needs "where am I running
  from" (`Restart-Elevated`'s UAC re-launch, `Get-ExeDirectory`'s
  session-cache folder) must check `$PSCommandPath` first for the dev/.ps1
  case, then fall back to
  `[System.Diagnostics.Process]::GetCurrentProcess().MainModule.FileName`
  for the compiled-exe case. Don't rely on `$PSCommandPath` alone or it'll
  work in dev testing and silently break in the shipped `.exe`.
- `pwsh` is not always present. Use `powershell.exe` for build scripts.
- `Get-PackageProvider -Name NuGet` needs `Install-PackageProvider
  -Scope CurrentUser` first on fresh machines (admin not required).
- `ps2exe` v1.0.18, installed via `Install-Module ps2exe -Scope
  CurrentUser`. `build.ps1` handles this. The build machine may have an
  older version (v0.5.0.34) already installed — if token still shows
  empty at runtime, run `Install-Module ps2exe -Scope CurrentUser -Force
  -AllowClobber` to upgrade.
- Config is baked into the `.exe` as **base64** (not a here-string) to
  avoid ps2exe parse failures. The marker is `##CONFIG_B64##`; build.ps1
  base64-encodes `config.json` before injecting.
- The decoded config is stored as **`$script:embeddedConfig`** (not bare
  `$embeddedConfig`) so that `Read-Config` can see it across the
  ps2exe-compiled scope boundary. Do not remove the `$script:` qualifier.
- The guard that checks whether the marker was replaced uses **`try/catch`
  on `[Convert]::FromBase64String`** — not a string comparison. The old
  `-ne '##CONFIG_B64##'` guard caused build.ps1's `Replace()` to replace
  both occurrences (marker AND the guard string), making the guard always
  false and the token always empty. Do not revert to the string comparison.
- **`Invoke-RestMethod` is NOT used** for HTTP calls — it misreads UTF-8
  Thai text on PS 5.1. All requests go through `Invoke-HttpUtf8`, which
  uses `System.Net.HttpWebRequest` with an explicit `StreamReader(…, UTF8)`
  to guarantee correct decoding. Do not replace it with `Invoke-RestMethod`.
- **`[string]$param = $null` becomes `""` in PS 5.1** — `$null -ne $param`
  is always `$true`. Use `if ($param)` (falsy-check) to test for a missing
  optional string. This matters in `Invoke-HttpUtf8`: the `$BodyJson`
  parameter uses `if ($BodyJson)` so GET requests don't write a body.
  Reverting to `$null -ne $BodyJson` will make every GET attempt to open a
  request stream and crash with "Cannot send a content-body with this verb."
- **`HttpWebRequest.GetResponse()` throws for any non-2xx** — wrap it in
  `try/catch [System.Net.WebException]` and read `$_.Exception.Response`
  stream to extract the actual error body before re-throwing. Without this,
  callers only see "500 Internal Server Error" with no context.
- **`Set-DOConfig` has NEVER been a real cmdlet.** Confirmed by direct
  testing (`Get-Command Set-DOConfig` resolves to nothing, elevated or
  not, on every machine checked): the `DeliveryOptimization` module only
  ever exported `Get-DOConfig`, `Get-DODownloadMode`, and
  `Set-DODownloadMode` — `Set-DOConfig` was a typo/confusion with the
  (real) `Get-DOConfig`. This was the cause of a real production bug
  (admin sets item 2 to "ปิด", applies, restarts, and finds it back to the
  old value) — every use of item 2 was silently falling straight to a
  registry-only fallback whose restart-reliability was never conclusively
  confirmed one way or the other. Fixed by calling the real
  `Set-DODownloadMode -downloadMode <CdnOnly|Internet>` — but that surfaced
  two further, real, confirmed problems in turn:
  1. **It runs `Invoke-CimMethod` under the hood, which hung indefinitely
     — no error, no UI update, whole dialog frozen — when called directly
     on this dialog's STA UI thread**, confirmed with items 1+2 ticked (a
     background job running the identical CIM call from a plain console
     process completed in well under a second, ruling out "the WMI
     provider itself is slow" — same class of apartment conflict as item
     4's DISM/RPC_E_CHANGED_MODE below, just manifesting as a silent hang
     instead of a thrown error). Fixed the same way as item 4: item 2 is
     `Start-DOModeJob`, an async job on a background MTA Runspace via
     `BeginInvoke`, with a `System.Windows.Forms.Timer` polling for
     completion (simulated progress on the shared `$progressBar`/
     `$lblApplyStatus`) and a hard 10s cutoff so a hang there can never
     freeze the dialog again — it surfaces as a normal, reported timeout
     instead. Because item 2 is no longer synchronous, item 4's own
     dispatch and everything after it (items 5/6/7/9/8, the final close)
     had to move into a `$continueAfterItem2` continuation — same "resume
     the rest of the sequence from an async completion callback instead of
     falling through linearly" shape `$continueAfterItem4` already uses
     one level in for item 4.
  2. **`Set-DODownloadMode` writes to the same registry tree Group
     Policy/Intune uses for this setting.** The instant anything writes
     there, Windows Settings' "Allow downloads from other devices" page
     shows "Some of these settings are managed by your organization" and
     **permanently greys out the real toggle** — confirmed in the field,
     and confirmed via `Get-DOConfig`'s `DownloadModeProvider` reporting
     `AdminProvider` after the fact. This has nothing to do with this
     dialog's own control-locking (`$dialogLock`/`$batchState` only ever
     disable buttons *inside* the IT-Tools window itself) — it's a genuine
     side effect of that specific cmdlet on the live OS setting, and it
     doesn't matter who calls it or how. **There is no supported way to
     clear an `AdminProvider`-set value back to "editable via the Settings
     UI"** — the `DeliveryOptimization` module exposes no
     clear/unset/reset method for this (confirmed via
     `Get-CimClass MSFT_DeliveryOptimizationConfig`: only `SetDownloadMode`
     and three rate-limit setters exist, nothing that removes a value),
     and the state isn't a plain registry key either — it lives in
     `dosvc`'s own state store
     (`...\ServiceProfiles\NetworkService\...\DeliveryOptimization\State\*.dat`),
     and even wiping those files (service stopped, all three `.dat` files
     deleted, service restarted) did **not** clear `AdminProvider` in the
     field, so the real backing store for that tag is still unknown.
     **This was an explicit, informed user decision, not an oversight**:
     a read-only-status-plus-"open the real Settings page" version was
     shipped first specifically to avoid this lock, then explicitly
     reverted back to writing via `Set-DODownloadMode` once the tradeoff
     was understood — controlling item 2 the same way every other item in
     this dialog works was judged worth more than keeping that one
     Settings page's toggle clickable. Only two options are offered
     (ปิด/เปิด → `CdnOnly`/`Internet`) rather than the original three —
     "LAN เท่านั้น" was dropped at the user's request to keep this a simple
     on/off choice.
  Every other `Set-*`/`Get-*` in this dialog was individually re-verified
  to be a real, existing cmdlet (`Rename-Computer`, `Set-WinSystemLocale`,
  `Set-TimeZone`, `Set-LocalUser`, `Get-WinUserLanguageList`/
  `Set-WinUserLanguageList`, `Install-Language`/`Get-InstalledLanguage`,
  `Set-Service`, `Get-ScheduledTask`/`Disable-ScheduledTask`/
  `Enable-ScheduledTask`) — item 2 was the one spot silently calling a
  name that never existed. Separately, item 6's `Sync-NtpTime`
  (`sc.exe`/`w32tm.exe`, external processes) and item 9's
  `Get-ScheduledTask`/`Enable-ScheduledTask`/`Disable-ScheduledTask` (CIM-
  based, same general technology as `Set-DODownloadMode`) were both
  audited for the same STA-thread-hang risk: external process calls don't
  need the calling thread to pump messages at all (categorically
  different from in-process `Invoke-CimMethod`), and the `ScheduledTask`
  cmdlets were directly reproduction-tested — a WinForms form calling them
  from its own `Shown` event (i.e. from inside an active `ShowDialog()`
  message pump, the same condition item 9 actually runs under) completed
  in ~2-3s for both the read and the write path, no hang. Neither item
  needed a fix.
- **`Test-ValidComputerName` (item 1) mirrors Windows' own real computer-
  naming rules**, not just "A-Z 0-9 - and ≤15 chars": also rejects a name
  that's all-digits (Windows disallows this for NetBIOS compatibility)
  and one that starts or ends with a hyphen. A name this function accepts
  won't turn around and get rejected by Windows itself a step later.
- **`cbNoExpiry` ("ไม่มีวันหมดอายุ") checkbox next to `$dtExpire`** — for AV
  that ships free/unlimited with Windows (Defender), which has no real
  expiry date. Checking it disables `$dtExpire` and sends `AVExpireDate=''`
  instead of a formatted date; `legacy._submit()` already treated an empty
  string as "clear the field" (`if val == "": val = None`) before this was
  added, so no backend change was needed. Pre-checks itself on load when
  `$script:Existing.AVExpireDate` is present but empty (server's `_fmt()`
  renders a NULL `antivirus_expiry` as `""`, not a missing key) — without
  this, re-running the collector on a machine whose web-edited record was
  deliberately set to "no expiry" would silently reintroduce a fake
  +1-year default and overwrite that. Mirrors `$dtExpire.Enabled` in every
  lock/unlock branch (existing-owner lock, stock-mode toggle) so the
  checkbox can't be toggled somewhere the date picker itself is locked.
  The web `/assets/{id}/edit` form (`asset_form.html`) has the same
  `#cbNoExpiry` checkbox for the same reason — checking it `disabled`s
  `#antivirusExpiryInput` so it's simply absent from the submitted form,
  which `_apply_asset_form()` already treats as "clear the field" via
  `parse_date(None) -> None` (no backend change needed there either).
  Pre-checks itself whenever `a.antivirus_expiry` is already `None` on
  an existing asset — unambiguous in this direction since it's reading
  the live DB column, not a re-serialized JSON field.
- **Submit button enable/disable rules** (managed by `Apply-EmployeeLock` +
  the existing-owner check in `Update-FormState`):
  - No employee selected → disabled
  - Employee selected → enabled (if config valid)
  - Stock mode (cbStock checked) → enabled regardless of employee
  - Machine already has owner in backend (`$script:Existing.User` non-empty) → disabled + all fields locked, message shown
- **Employee dropdown selection must always overwrite Email/Phone/Telegram
  ID/Dept/Branch — clearing them when the newly-picked employee has no value
  on file, not just skipping the assignment.** The `cbUser.Add_SelectedIndexChanged`
  handler used to do `if ($emp.telegram_chat_id) { $tbTelegram.Text = ... }`
  with no `else`, so switching from an employee/machine-owner that *had* a
  Telegram ID to one that doesn't left the stale ID sitting in the textbox
  (it can arrive from `$script:Existing` pre-filling the field with this
  machine's *previous* owner's Telegram ID before the technician reselects).
  On submit, that stray ID reaches `_resolve_employee()` in `legacy.py`,
  which matches on `telegram_chat_id` **before** name — it finds the
  unrelated old employee row and `backfill()` renames it to the newly typed
  name, producing what looks like a duplicate employee (two rows, same
  name, one with the phantom Telegram ID and asset count, one untouched).
  Fixed by always setting `$tbEmail.Text` / `$tbPhone.Text` /
  `$tbTelegram.Text` to the matched employee's value **or `''`** — never
  leave the previous selection's text in place. Duplicate rows already
  created by this bug must be cleaned up manually (transfer assets off the
  bad row via the asset detail page's Transfer, then delete the row from
  `/employees`) — the fix only prevents new ones.
- **The employee combo (`cbUser`) is `DropDownStyle = 'DropDown'`, not
  `'DropDownList'`** — lets the tech type to filter a long employee list
  (`AutoCompleteMode = SuggestAppend` / `AutoCompleteSource = ListItems`).
  Because of that, the match-and-autofill logic (`Sync-SelectedEmployee`)
  is wired to **both** `Add_SelectedIndexChanged` *and* `Add_Leave`, not
  just the former — a `DropDown`-style combo only fires
  `SelectedIndexChanged` when an item is picked via the open dropdown
  (click or keyboard); typing the exact name from the AutoComplete
  suggestion and tabbing away never sets `SelectedIndex`, so relying on
  `SelectedIndexChanged` alone would leave `$script:SelectedEmp` (and the
  submit-button gate) stale for that flow. For the same reason, the
  submit-button validation checks `$script:SelectedEmp`, **not**
  `$cbUser.SelectedItem` — the latter is `$null` after a typed-then-tabbed
  selection even though a valid employee is in fact selected.
- `build.ps1` embeds `settings.ico` (repo root) as the exe icon if the
  file exists; uses hashtable splatting for `Invoke-PS2EXE` parameters.
- `AppsScript.gs` is **not** embedded in the `.exe` — the here-string
  embedding caused ps2exe runtime parse errors and the variable was
  unused. The file exists as reference only.
- Built binary goes to `client/output/ITAssetSync.exe`.
- If the `.exe` cannot reach the backend on startup, it automatically
  shows the Server Setup dialog so the user can correct the URL.
- Users can override `webAppUrl` at runtime via the Server Setup dialog
  (persisted to `%LOCALAPPDATA%\ITAssetSync\server.json`); the token
  stays from the baked config.
- **Logout button** ("ออกระบบ") in the main window calls `Clear-Session`
  (wipes `session.json` and nulls `$script:Session`) then sets
  `$script:LogoutRequested = $true` before closing the form. The
  entry-point `while ($true)` loop re-runs `Ensure-LoggedIn` (shows
  login dialog — including the "เปลี่ยน URL" link for URL changes); if
  that login succeeds the loop reopens the main window, if the user
  cancels/closes it instead the loop `break`s and the app exits — see
  "Login is mandatory" below. Closing via "ปิด" leaves `LogoutRequested =
  $false` and exits the loop normally.
- **Login is mandatory — canceling or closing the login dialog exits the
  app, it never falls through to the main window.** The entry point does
  `if (-not (Ensure-LoggedIn)) { exit 0 }`, and the post-logout re-login
  in the `while ($true)` loop does the same (`break` instead of
  continuing). This was previously `Ensure-LoggedIn | Out-Null` — the
  boolean result was discarded, so canceling login (Cancel button, the
  window's own X, or abandoning "เปลี่ยน URL" partway) still silently
  opened the fully-working main window. Confirmed as a real-world bug: a
  tech closing the login dialog (thinking that closes the whole app) saw
  the main window open anyway with no login performed. The main window
  was reachable without logging in because `Invoke-WebApp` *always* sends
  the static `Config.token` (Phase A, baked into the `.exe`, independent
  of login) on every request regardless of whether a Bearer session
  exists — the server accepts that token on its own (see "Authentication
  model"), so an unauthenticated collector could still fully operate.
  Gating entry to the main window on a successful `Ensure-LoggedIn` is
  what actually closes this off; `Invoke-WebApp` still sends both the
  static token and the Bearer header together when logged in, unchanged
  — that dual-send is fine (harmless, server-documented) once nothing can
  reach it without logging in first.
- **Single-instance guard**: a `Global\ITAssetSync_SingleInstance` named
  `System.Threading.Mutex`, acquired right at the top of the entry point
  (before even `Read-Config`), refuses a second launch with a MessageBox
  and `exit 0` instead of opening a second copy. `Global\` (not a plain
  session-local name) so it blocks across different Windows logins on the
  same machine too (e.g. one local session, one over RDP) — two copies
  racing the same `session.json` cache file, or two winget jobs (item 8)
  firing at once, produced confusing errors rather than corruption, but
  there was no reason to allow it. Mutex creation is wrapped in its own
  `try {} catch {}` that **fails open** (lets the app launch normally) if
  acquiring a `Global` mutex itself errors (can happen on a locked-down
  machine) — missing this check occasionally is far cheaper than the app
  refusing to start at all over an unrelated permission quirk. Held via
  `$script:AppMutex` for the process's lifetime; released automatically
  by Windows when the process exits, no explicit `ReleaseMutex()` needed.
  Verified with two real processes: second launch while the first holds
  the mutex correctly fails to acquire it; a third launch after the first
  exits correctly acquires it again. **Re-verified against the real
  compiled `.exe` after the WinForms→WPF migration** (user asked to
  explicitly confirm this still holds post-redesign): launched
  `client/output/ITAssetSync.exe` twice — the first opened normally
  (Login dialog), the second immediately showed the "กำลังทำงานอยู่แล้ว"
  MessageBox and never opened a second window. Mechanism is untouched by
  the WPF rewrite (it's plain `System.Threading.Mutex`, unrelated to
  WinForms/WPF either way) — this was a confirmation, not a fix.

## Windows Config dialog (`Show-SystemSettingsDialog`, collector)

The "ตั้งค่า Windows" button on the main collector window opens a secondary
admin-tools form — unrelated to asset submission, just a curated set of
Windows settings IT commonly wants to push from one tool while already on
site at a machine. Lives entirely in `ITAssetSync.ps1` alongside the
asset-sync form; `client/test-syssettings.ps1` is a **read-only** headless
harness (never calls any `Set-*`) for sanity-checking the `Get-*` side
without opening the GUI — reuse that pattern for any new item's `Get-*`
helper rather than adding a new ad-hoc test script.

- Every item follows the same shape: a `Get-*` (no admin needed) that reads
  the current value into a master `CheckBox`'s label, paired child controls
  (radio/combo/textbox) that stay `Enabled = $false` until the checkbox is
  ticked, and a `Set-*` applied only from the single shared "ตกลง (Apply)"
  button — **not** one Apply button per item. Ticking several items and
  clicking Apply once already applies all of them in one pass and shows one
  combined "ทำสำเร็จ:" / "ผิดพลาด:" summary — don't add a "do this one now"
  per-section button, the whole point of this design is one batch.
- Items needing `HKLM`/system policy access (1 Rename, 2 Delivery
  Optimization, 3 System Locale, 6 Time Zone, 7 account password) get
  `if (-not $elevated) { $cbN.Enabled = $false; $cbN.Text += '  [ต้อง Admin]' }`.
  Item 5 (input hotkey) writes `HKCU` only and is deliberately **not**
  gated — no admin needed for a per-user setting. Item 4 (display language)
  is not elevation-gated either — since the "Add a language" rework (see
  below), all it ever does itself is `Set-WinUILanguageOverride`, a
  per-user call that needs no admin rights.
- **The top warning banner's item list must be kept in sync with every
  `if (-not $elevated)` gate below it** — found via audit that item 6 (Time
  Zone) was already being disabled when not elevated but the banner text
  never mentioned it, silently telling non-admin users only 1/2/3/4 were
  locked. Fixed alongside adding item 7 (both are elevation-gated, both are
  now listed). Any new admin-only item needs the same banner update, or a
  non-admin user will tick a checkbox that's actually still disabled and
  get no explanation why. Item 9 (Windows Update, below) was added to this
  same list when it was introduced — don't repeat the item-6 omission.
- **Item 4 (`เพิ่ม Thai เข้ารายการ` / `ตั้ง Thai เป็น Display`) runs
  asynchronously via `Start-LanguagePackJob`, verifies the language pack
  is actually confirmed installed, and reports real failures — it does
  not silently "succeed" on a failed download anymore.** This replaced an
  earlier synchronous `Add-LanguageAndDisplay` (now deleted entirely) in
  two stages:
  1. First, `Install-Language`'s swallowing `try { ... } catch {}` was
     removed so a real failure (no internet, Windows Update servicing
     busy, etc.) reached the caller instead of silently reporting
     "success" with nothing actually installed, and a `Test-LanguagePackInstalled`
     helper (checks `Get-InstalledLanguage` first, falls back to
     `Get-WindowsCapability -Online -Name "Language.Basic~~~$Tag~*"` for
     builds missing that module) was polled for up to 90s after
     `Install-Language` returns, since some builds finish committing the
     capability a few seconds after the cmdlet returns.
  2. That synchronous version then hit a second, real, separate bug:
     **`Install-Language`/`Get-WindowsCapability` (DISM under the hood)
     throw `Cannot change thread mode after it is set` (`RPC_E_CHANGED_MODE`)
     if called on the same thread as the "international settings" cmdlets
     (`Get/Set-WinUserLanguageList`, `Get/Set-WinUILanguageOverride`)** —
     a real, documented conflict, not a timing/flakiness issue. DISM wants
     an MTA apartment; the main thread is STA (required by ps2exe's
     `-STA` build flag, the WinForms message loop, and the
     international-settings cmdlets themselves, which are STA-only). A
     .NET thread can only commit to one COM apartment model for its life.
     Confirmed by testing: calling the DISM-touching calls non-elevated
     reproduced the exact error; moving them to a fresh thread with
     `ApartmentState = MTA` made the same non-elevated call fail with a
     plain "Access is denied" instead (the real barrier elevation exists
     to solve), confirming the thread-mode conflict itself was gone.
  3. **Then a third, real, production report: with the crash fixed, item
     4 could for the first time actually reach a real multi-minute
     language-pack download — and the whole dialog froze solid for that
     entire duration with zero visible feedback**, since the synchronous
     version blocked the UI thread's own message pump (no repaint, no
     Timer ticks, nothing) for as long as `Install-Language` took. This
     is what `Start-LanguagePackJob` actually fixes: `Install-Language` +
     the verification poll now run on a background MTA Runspace via
     `BeginInvoke` (not a blocking `Invoke`), with a `System.Windows.Forms.Timer`
     on the main thread polling for completion — same architecture as
     `Start-WingetJob` for item 8, and it's what makes a live status
     label, a progress bar, mouse-wheel scrolling, and moving/minimizing
     the window all keep working *while the pack downloads*, instead of
     the dialog appearing hung. Confirmed by testing: a watch `Timer` on
     the same form kept ticking throughout the job's run, proving the UI
     thread's message loop never blocks. `Test-LanguagePackInstalled` is
     re-declared inside the Runspace via
     `$ps.AddScript("function Test-LanguagePackInstalled { ${function:Test-LanguagePackInstalled} }")`
     as an earlier statement on the same `[powershell]` instance (a fresh
     Runspace has no visibility into the caller's functions;
     `${function:Name}` yields a function's body as text).
  Adding the language to the preference list (`Get/Set-WinUserLanguageList`)
  stays inline in the `btnOK` handler before starting the job — that part
  is fast and STA-only, no reason to move it off the main thread. On
  success, `$needsRestart` is set — a newly-installed language pack needs
  a restart to fully apply system-wide (spell check, handwriting, etc.),
  same reasoning as Rename/System Locale. `Start-LanguagePackJob`'s
  progress bar fill is **deliberately simulated (not real %)** — there is
  no percentage available from `Install-Language` itself, so it creeps
  toward 90% over ~30-40s and holds until the job actually completes,
  then jumps to 100.
- **Ticking items 4 and 8 together now genuinely requires the sequencing
  it looks like it needs, unlike before this rewrite.** Because item 4 is
  now async too, `$btnOK`'s handler can't just fall through linearly from
  item 4 to items 5-9 to item 8 the way it did when item 4 was
  synchronous — the items after 4 (5/6/7/9, then item 8 if ticked) are
  factored into a shared `$continueAfterItem4` scriptblock, called either
  immediately (item 4 not ticked, or its instant `rbDispSetEn` branch) or
  from `Start-LanguagePackJob`'s own `-OnComplete` (the two branches that
  actually install something). `$applied`/`$errors`/`$needsRestart` are
  threaded through as explicit parameters to `$continueAfterItem4` rather
  than relying on closure capture timing, to avoid exactly the kind of
  stale-snapshot bug that closures over mutable state are prone to.
- **`$form` and `$dialogLock` are threaded into `$continueAfterItem4` (and
  its nested `$onWingetComplete`) as explicit parameters (`$formRef`/
  `$lockRef`), same as `$applied`/`$errors`/`$needsRestart` above — not
  read via `$script:` from inside the closure.** Hit in the field with
  items 1+2 ticked (no item 4/8 involved, so no async job at all): "The
  property 'Tag' cannot be found on this object" — PowerShell's error for
  setting a property on `$null` — right at `$form.Tag = ...` inside
  `$continueAfterItem4`. A first attempt aliased `$form` to a `$script:`
  variable (`$script:WCDialogForm`) on the theory that `$script:` scope is
  a direct, closure-proof lookup — **this did not fix it**: a real
  follow-up field report hit the exact same error afterward (now caught by
  the added `try/catch` safety net rather than crashing outright, but
  still firing), and additionally left the dialog completely unresponsive
  afterward, because `foreach ($c in $dialogLock)` in the catch block was
  *also* a closure-captured reference and silently iterated over nothing.
  The actual mechanism: `$continueAfterItem4` and `$onWingetComplete` are
  built via `.GetNewClosure()`, and a `$script:`-qualified variable
  reference from *inside* a `.GetNewClosure()`'d block resolves against
  that closure's own private session state, not the real script-file-level
  scope the variable was originally set in — so `$script:WCDialogForm`,
  set once in the outer function body before any closure exists, is never
  visible from inside a closure built later, regardless of nesting depth.
  Plain (non-`$script:`) local variables referenced inside a scriptblock
  *do* get captured correctly by `.GetNewClosure()` — that's exactly why
  `$applied`/`$errors`/`$needsRestart`/`$deferredApplied` already worked —
  so the fix generalizes that same pattern to `$form`/`$dialogLock`
  instead of reaching for `$script:` a second time. The finalization block
  keeps its `try/catch` safety net around the `.Tag`/`.Close()` calls —
  if this (or anything like it) still somehow fails, it shows a normal
  error `MessageBox` and re-enables `$lockRef` instead of freezing into a
  native unhandled-exception dialog with no way out.
- If any *applied* item needs a restart (currently: Rename, System Locale —
  tracked via the shared `$needsRestart` flag inside the Apply handler),
  `Show-RestartPrompt` pops up afterward with an explicit choice: "ตกลง
  (รีสตาร์ทใน 10 วิ)" (`shutdown.exe /r /t 10`) or "ยกเลิก" (close, restart
  manually later) — auto-closes with **no** restart after a 10-second
  countdown if the user doesn't pick either. Don't restart unprompted just
  because a change needs one.
- **Item 7 (`ตั้งรหัสผ่านบัญชี Windows`)** sets a **local** Windows account's
  password via `Set-LocalUser` (the built-in `LocalAccounts` module — same
  "native cmdlet over shelling out" style as every other `Set-*` here).
  Deliberately targets a **picker of every local account on the machine**
  (`Get-LocalAccountsList`, disabled ones shown with a "(ปิดใช้งาน)" suffix
  in the combo, not filtered out) rather than being hardcoded to only ever
  touch `$env:USERNAME` — an IT tech visiting a machine with multiple
  local accounts (or the one they need is currently disabled) must still
  be able to target a different account, not just whoever happens to be
  logged in. **The combo's initial *selection*, however, defaults to
  whichever account matches `$env:USERNAME`** (falls back to index 0 if
  the current user isn't in the local-account list at all, e.g. a domain
  account) — this only saves the common "reset my own password" case an
  extra dropdown click and does not remove any other account from the
  list; picking a different row still works exactly as before. The
  optional "บังคับให้เปลี่ยนรหัสผ่านตอน login ครั้งถัดไป" checkbox is a separate
  ADSI `PasswordExpired` flag set in `Set-LocalAccountPassword` — there is
  no such parameter on `Set-LocalUser` itself, so don't try to fold it into
  that one call. Both the new-password and confirm-password textboxes
  (`$tbPw1`/`$tbPw2`) have their own independent "แสดง/ซ่อน" toggle button
  (`$btnShowPw1`/`$btnShowPw2`) flipping `UseSystemPasswordChar` — enabled
  and disabled together with the rest of item 7's controls via `$cb7`'s
  `CheckedChanged` handler, same as every other child control in this
  section.
- **The shared Apply flow (`$btnOK`'s handler) always confirms before
  doing anything, locks the whole dialog for its entire run (not just
  while item 8's job is active), and shows live per-item status +
  progress.** All three were added after real usage feedback:
  - **A Yes/No `MessageBox` fires before any item runs**, regardless of
    which items are ticked — a stray click must never start applying
    changes (some hard to reverse) with no chance to back out. Answering
    anything but Yes is a no-op; nothing is locked or touched.
  - **`$script:ApplyBatchRunning` is set `true` right after that
    confirmation, before item 1 even runs — not only when item 8 ends up
    ticked.** Every item's group box (`$gb1`-`$gb7`, `$gb9`, `$gb10`),
    `$cb8` itself, and `$btnElev`/`$btnCancel`/`$btnOK` are disabled at
    that point and stay disabled until the whole run finishes, because
    item 4 (like item 8) can now run for minutes in the background (see
    item 4 above) — the dialog must stay fully locked for that whole
    window, not just during item 8's own job. `Add_FormClosing`'s
    `$script:ApplyBatchRunning` check (see item 8 below) is what actually
    enforces "can't close at all" for this whole span.
  - **A shared `$lblApplyStatus` label and `$progressBar`** (added above
    the bottom button row) show which item is currently running,
    refreshed via `[System.Windows.Forms.Application]::DoEvents()` right
    after each status-text update so it's visible even between fast,
    synchronous items. For item 4 specifically, `$progressBar` shows the
    simulated 0-100 fill described above; for item 8, it switches to
    `Marquee` style (real per-package progress isn't worth parsing out of
    winget's text output) while `$gb8`'s own status label + output box
    keep showing the real detail as before.
  - **`$form.MinimizeBox = $true`** (every other dialog in this file
    leaves it `$false`) — added specifically so the window can be gotten
    out of the way during a multi-minute item 4/8 run instead of sitting
    there locked and unusable on screen.
  - **A `$form.Add_MouseWheel` handler manually adjusts `AutoScrollPosition`**
    so scrolling the dialog's content keeps working even when the mouse
    is over a disabled `GroupBox` — a disabled child control can swallow
    the wheel event before the Form's own `AutoScroll` ever sees it.
    Moving the window via its title bar and (per the point above)
    minimizing it are unaffected by any of this either way, since both
    are handled by the Form's own non-client chrome, entirely separate
    from child-control `Enabled` state.
- **Item 8 (`อัปเดตโปรแกรม` — winget) went through two designs before landing
  on the current one: standalone-only, then a hybrid opt-in checkbox
  alongside standalone buttons, and finally fully folded into the
  checkbox+shared-Apply pattern with no standalone buttons at all** — the
  hybrid version was explicitly rejected by the user as soon as it shipped
  ("having both a checkbox AND separate buttons that do overlapping work
  is redundant"). The current design: `$cb8` — "อัปเดตโปรแกรมทั้งหมด (winget)
  — รอจนเสร็จก่อนค่อยรีสตาร์ท" — is the *only* control for this item.
  Unticked, Apply skips it entirely (same as any other unticked item, and
  restarts immediately if items 1-7/9 need one). Ticked, `$btnOK`'s
  handler applies items 1-7/9 exactly as before, then runs `winget upgrade
  --all --include-unknown --silent --accept-package-agreements
  --accept-source-agreements` via `Start-WingetJob`'s `-OnComplete` hook
  and defers closing the dialog (and showing the summary/restart prompt)
  until that hook fires. `--include-unknown` is included on purpose —
  without it winget skips any package whose installed version it can't
  determine (shown as "Unknown" in `winget list`), which silently
  under-covers "update everything supported." Not gated on `$elevated` —
  user-scope package upgrades work fine unelevated; winget itself just
  skips whatever system-scope package it can't touch without admin, same
  "best effort" shape as every other item.
  - **The window refuses to close at all while the ticked job runs —
    confirmed as wanted, not just "disable while busy."** The whole dialog
    is already locked for the entire Apply run by this point (see "the
    shared Apply flow" above, not something item 8 sets up itself); item
    8 passes that same `$dialogLock` array (`$gb1`-`$gb7`, `$gb9`, `$gb10`,
    `$cb8`, `$btnElev`/`$btnCancel`/`$btnOK`) to `Start-WingetJob`'s
    `-ButtonsToDisable` so it gets re-enabled at the right moment.
    `$gb8` itself (item 8's own box, holding the status label + output
    box) is deliberately **not** in that list — the user explicitly wants
    to see live status/output while it runs, not have it grey out too.
    `Add_FormClosing` checks `$script:ApplyBatchRunning` first and, if
    true, sets `$_.Cancel = $true` and returns immediately — **no
    cleanup, no graceful close of any kind** while it's true; Cancel, the
    window's X, and Alt+F4 all funnel through the same `FormClosing`
    event, so all three are blocked identically. The only way to abort
    during this window is ending the process itself (Task Manager), which
    is the explicit intent, not an oversight. `$onWingetComplete` (the
    `-OnComplete` callback) sets `$script:ApplyBatchRunning` back to
    `$false` *before* calling `$form.Close()`, which is what lets that
    specific close succeed — `FormClosing` re-checks the flag on every
    close attempt, including this one.
  - `Test-WingetAvailable` (`Get-Command winget`) gates `$cb8` itself now
    (disabled, with an explanatory message in the output box, if winget
    isn't present — older/stripped-down images may lack "App Installer")
    rather than gating two now-removed buttons.
  - `Start-WingetJob` reads winget's stdout/stderr via **two independent
    background PowerShell `Runspace`s** (one per stream, each running
    `$script:WingetStreamReaderScript` via `[powershell]::Create()` +
    `.BeginInvoke()`) that enqueue lines into a shared `ConcurrentQueue`,
    plus a `System.Windows.Forms.Timer` that drains the queue into the
    output box and polls for completion. Two other approaches were tried
    first and both failed in ways only caught by actually running the
    compiled `.exe`, not by reading the code:
    - **A raw `[System.Threading.Thread]::new([System.Threading.ThreadStart]{...})`
      running a bare scriptblock crashes the entire host process.**
      Confirmed by isolated test: even a trivial scriptblock (just
      `Start-Sleep` + a queue enqueue) silently took down the whole
      process some moments after being invoked on a hand-created thread
      with no PowerShell `Runspace` of its own — no error dialog, no
      message, matching a real production report of "clicked ตรวจสอบอัปเดต,
      nothing showed, then after a while the whole program just closed."
      A `Runspace` is a fully separate, properly-initialized engine
      instance; a raw thread is not, and PowerShell scriptblocks need one
      to execute at all. **Never invoke a PowerShell scriptblock on a raw
      `System.Threading.Thread`** — use `[runspacefactory]::CreateRunspace()`
      + `[powershell]::Create()` + `.BeginInvoke()` for any real background
      execution.
    - **`Register-ObjectEvent` on `OutputDataReceived`/`ErrorDataReceived`
      does *not* crash, but its queued action only runs in one big burst
      around when the child process exits, not incrementally while
      `$form.ShowDialog()` is blocking the message pump** — confirmed by
      tick-by-tick logging showing `dequeued=0` for several ticks in a
      row, then all lines at once right as the process finished. That
      defeats "live output for a long-running command," so it was
      replaced with the Runspace approach above, which isn't subject to
      that engine-idle dispatch delay.
  - The two readers are independent Runspaces (one per stream) rather
    than one reader handling both streams in turn — if winget fills the
    stderr pipe buffer while the reader is still blocked reading stdout
    (or vice versa), the child process stalls waiting for someone to
    drain the full pipe, and never reaches the EOF the reader is waiting
    on either. Two readers can't deadlock each other this way.
  - **`Start-WingetJob` returns a job handle (`IsDone` + a `Cleanup`
    scriptblock)** that `Show-SystemSettingsDialog` stores in
    `$script:CurrentWingetJob`. `Cleanup` kills the process (if not
    already exited) and stops/disposes both `[powershell]` instances and
    their Runspaces — this exists for the historical/defensive case where
    a job is somehow still running and `FormClosing`'s
    `$script:ApplyBatchRunning` hard-block above didn't fire (e.g. a
    future code path that sets `$script:CurrentWingetJob` without also
    setting that flag). Under the current design `$script:ApplyBatchRunning`
    is always `true` for the entire time item 8's job can be running (it's
    only ever started from the one `$cb8.Checked` branch, which sets both
    together), so in practice `FormClosing` cancels the close outright
    before ever reaching this `Cleanup` call — closing mid-run isn't
    possible anymore; the window simply refuses.
  - `client/test-syssettings.ps1` only checks `Test-WingetAvailable` (the
    read-only `Get-*`-equivalent for this item) — never calls
    `Start-WingetJob`, consistent with that script being read-only.
- **Item 9 (`ตั้งค่า Windows Update` — เปิด/ปิด)** turns Windows' own automatic
  update checking/installing on or off, back on the normal checkbox +
  radio + shared "ตกลง (Apply)" pattern every item except 8 follows
  (unlike item 8, this is instant, no streaming output needed). Elevation-
  gated like items 1/2/3/6/7 (registry under `HKLM:` + service control both
  need admin) — listed in the top warning banner alongside them.
  - **Four independent layers are applied together, not just one** —
    `Set-WindowsUpdateEnabled` in `ITAssetSync.ps1`: (1) the AU Group
    Policy registry keys (`HKLM:\SOFTWARE\Policies\Microsoft\Windows\
    WindowsUpdate\AU` → `NoAutoUpdate`/`AUOptions`), (2) the `wuauserv`
    service itself (`Stop-Service` + `Set-Service -StartupType Disabled`),
    (3) every scheduled task under `\Microsoft\Windows\WindowsUpdate\`
    (`Disable-ScheduledTask`), and (4) `SetDisableUXWUAccess` under the
    **parent** `...\WindowsUpdate` policy key (not the `\AU` subkey) — the
    actual "Remove access to use all Windows Update features" policy. None
    of the four is reliable — or sufficient — alone on modern Windows
    10/11: a bare service-disable is well known to get silently reset by
    the Windows Update Medic Service, while the AU policy keys are honored
    directly by the Windows Update client on every edition (including
    Home) and aren't something Medic resets. **Layer 1 (AU policy) only
    stops automatic background scan/download/install — it does NOT grey
    out the manual "Check for updates" button in Settings.** Confirmed by
    testing in production use: with only layer 1 set, Settings → Windows
    Update still showed "You're up to date" with a live "Check for
    updates" button, and clicking it successfully found and offered a
    pending update. Layer 4 (`SetDisableUXWUAccess`) is what actually
    disables/greys out that button and the rest of the page — it was
    missing from the first version of this feature and added once this
    gap was found.
  - **Verifies the result, doesn't trust each individual step** —
    `Get-WindowsUpdateStatus` reads the AU policy key, the
    `SetDisableUXWUAccess` key, and the service's `StartType`, and reports
    "ปิดใช้งาน" if *any* of the three says disabled (a partially-applied
    state must never read as "เปิดใช้งาน"). After applying,
    `Set-WindowsUpdateEnabled` re-checks `Get-WindowsUpdateStatus` against
    what was requested and `throw`s if it doesn't match — same "confirm,
    don't assume" principle as `Start-LanguagePackJob` above (see item
    4). A scheduled task that individually failed to toggle doesn't fail
    the whole operation on its own, since the policy keys alone already
    stop real update checks/installs and the UI access to trigger them.
  - **No restart needed** — unlike items 1/3/4, none of the four layers
    here requires a reboot to take effect; `$needsRestart` is never set
    for item 9.
  - `client/test-syssettings.ps1` only calls `Get-WindowsUpdateStatus` (the
    read-only side) — never `Set-WindowsUpdateEnabled`, same read-only
    convention as every other item in that script.
- **Item 10 (`SmartCleanAI`) launches an external interactive tool
  (Win11Debloat's own console menu), same "own immediate button, not part
  of the checkbox+Apply pattern" shape as item 8.** Gated on `$elevated`
  like items 1/2/3/6/7/9 — most of what the tool does needs admin rights
  — and added to the top warning banner's list.
  - Runs `& ([scriptblock]::Create((irm "https://debloat.raphi.re/")))`
    in a **new, separate `powershell` process** (`Start-Process powershell
    -ArgumentList @('-NoExit', '-Command', ...)`), not inline in this
    process — Win11Debloat presents its own interactive console menu and
    the user needs a real window to interact with it in, same reasoning
    as item 8 shelling out to `winget` as a child process rather than
    trying to embed it.
  - **No `-Verb RunAs` on that `Start-Process` call** — the button itself
    is only enabled when `$elevated` is already true, and a child process
    launched from an already-elevated parent inherits that elevation.
    Adding `-Verb RunAs` here would trigger a second, redundant UAC
    prompt for no reason.
  - **This is the one item that downloads and runs unpinned third-party
    code from the internet with full admin rights, and its changes are
    generally not easily reversible** — unlike everything else in this
    dialog (which either goes through winget's signed package store, or
    a value this dialog sets/reads directly). `raphi.re` is the real
    Win11Debloat project's own shortlink (a known, reputable open-source
    debloat tool, not a random domain), which mitigates the "is this
    legitimate" concern but not the "no hash/signature pinning at fetch
    time" one. For that reason it does NOT get to skip confirmation
    entirely the way item 8's two buttons do: a single Yes/No
    `MessageBox` fires before launch. This was a deliberate call — the
    user initially wanted zero friction here (matching item 8's
    "immediate, no confirmation" shape) but agreed a lightweight confirm
    was worth keeping given the blast radius, rather than genuinely no
    prompt at all.

### 2-Tab Windows Config Dialog (Restart vs No Restart)

Items 1 (Rename), 3 (System Locale), and 4 (Display Language) can leave
`$needsRestart = $true`; items 2, 5, 6, 7, 8, 9, 10 never do. To prevent
admins from mixing restart-needing actions with non-restart-needing ones
and losing track of pending state, the dialog is split into two tabs:
"ต้องรีสตาร์ทเครื่อง" (Tab 1) and "ไม่ต้องรีสตาร์ทเครื่อง" (Tab 2). Each tab has its
own independent Apply button. Ticking checkboxes in one tab and applying
only runs the items in that tab. The action buttons are placed in a 
`Dock=Bottom` panel to prevent them from falling off-screen on low
resolutions.

### Item 7 (password) never restarts — optional logout prompt instead

A local account password change is live the instant `Set-LocalUser`
returns; Windows does not require a restart *or* a forced logout for it
to take effect (confirmed — this is standard IT practice for resetting a
local account's password remotely without disrupting an active session).
So item 7 never sets `$needsRestart` and belongs in Tab 2. Instead, when the
account item 7 just changed is the **same account this tool is currently running as**
(`$uName -eq $env:USERNAME`, checked right where the password is applied
in the Tab 2 Apply continuation handler), a separate `$needsLogout` flag is set and
threaded through the same continuation chain as `$applied`/`$errors`/
`$needsRestart` (including the item 8 deferred-completion path) into
`$form.Tag`. After `ShowDialog()` returns, `if ($r.NeedsRestart) {
Show-RestartPrompt } elseif ($r.NeedsLogout) { Show-LogoutPrompt }` —
restart takes priority on the (currently impossible, given they are separated
into different tabs now) chance both were somehow true at once.

`Show-LogoutPrompt` mirrors `Show-RestartPrompt`'s shape (10s
auto-cancel-to-safe-default countdown, Yes/No) but calls `shutdown.exe
/l` on confirm — **not** a restart, and **not** forced. This is purely a
"let the tech verify the new password actually works before leaving the
site" convenience, never a requirement, which is also why it's skipped
entirely when the changed account isn't the one currently logged in
(resetting some *other* local account on a shared machine has no active
session of its own to verify by logging out of). `shutdown /l` has no
`/t` grace-period switch the way `/r /t 10` does — only this popup's own
decision window counts down; clicking ตกลง logs off immediately with no
further delay to save work.

### Item 7's account combo defaults its selection to the current user

The picker still lists every local account (see above) — this only
changes which row is *pre-selected* when the dialog opens.
`$curUserIdx7` scans `$localUsers7` for a `Name` matching `$env:USERNAME`
while building `$cbUser7`'s items and, if found, selects that row instead
of always index 0. Falls back to index 0 if the current user isn't in
the local-account list at all (e.g. a domain account with no matching
local one). Saves the common "reset my own password" case a dropdown
click; picking a different account still works exactly as before.

### App version display (`$script:APP_VERSION`)

A plain string constant near the top of `ITAssetSync.ps1`, shown in the
title bar and a small `StatusStrip` at the bottom of both the main
window and the Windows Config dialog. Added after repeated back-and-forth
during a bug report where it was unclear whether the tester was actually
running a freshly-built `.exe` or a stale one left over on a USB stick —
bump this on every change that ships in a new build so a rebuilt `.exe`
can be told apart from a stale one at a glance, instead of comparing
build timestamps against commit timestamps by hand. `StatusStrip` (not
an `Anchor`'d Label) specifically because `Dock = Bottom` shrinks the
form's own client area automatically, so it stays pinned to the visible
bottom edge correctly even with `$form.AutoScroll` on and content taller
than the window — an anchored label fights with AutoScroll in ways that
aren't worth the trouble here.

### Apply flow hardening: no exception can leave the dialog unclosable

Real field report: the Windows Config dialog would render fine, then
freeze solid with no visible error — Cancel, the window's X, and Alt+F4
all did nothing — forcing a Task Manager kill. Root cause: `$onDOComplete`
(item 2) and `$onLangComplete` (item 4) call `& $continueAfterItem2` /
`& $continueAfterItem4` synchronously, but they fire from a
`System.Windows.Forms.Timer`'s `Tick` event (inside `Start-DOModeJob` /
`Start-LanguagePackJob`), **not** from `$btnOK`'s own Click call stack.
Every individual item (1/3/5/6/7/9) already has its own try/catch, but
nothing wrapped the *continuation dispatch itself* — an exception
anywhere else in that chain (a bug in bookkeeping, a null reference, etc.)
would escape unguarded from a Timer tick, which WinForms surfaces as a
native "Unhandled exception has occurred" dialog. Critically, escaping
there means `$batchState.Running` never gets reset back to `$false`, and
`Add_FormClosing` refuses to close the dialog *unconditionally* while
that flag is true (see "the shared Apply flow" above) — so once this
happens, there is no way out except killing the process.

Fix: both `$onDOComplete` and `$onLangComplete` now wrap their entire
body (not just the final `$formRef.Tag`/`.Close()` step, which already
had its own inner try/catch) in try/catch that resets `$batchState.Running`,
re-enables `$dialogLock`/`$lockRef`, and shows a normal error `MessageBox`
on any exception. `$btnOK`'s own Click handler got the same top-level
try/catch around its synchronous body (everything after the initial
confirm prompt), as a safety net for exceptions that occur in the
synchronous dispatch path but aren't already caught by a more specific
per-item try/catch. `$onWingetComplete` (item 8) didn't need this — it
already resets `$batchState.Running = $false` *before* its own
`Tag`/`.Close()` try/catch, so that path was already safe.

### 2-tab redesign reintroduced this bug in a worse form — fixed via factory functions

The single-`$btnOK` design above was later replaced by the 2-tab layout
(`$t1.BtnApply`/`$t2.BtnApply`, see "2-Tab Windows Config Dialog" below),
and that refactor silently reintroduced the exact same crash class the
section above fixed — confirmed by a real field report (item 7 password
change, unhandled `System.Management.Automation.RuntimeException: The
property 'Text' cannot be found on this object`) and reproduced in
isolation with a minimal WinForms + `.GetNewClosure()` harness outside
this codebase. The root cause is actually **broader** than the original
finding: it's not only `$script:`-qualified variables that fail inside a
`.GetNewClosure()`'d scriptblock — **`.GetNewClosure()` called *directly*
inside the exact scriptblock wired to `Add_Click` (i.e. the literal .NET
event delegate) does not capture *any* of the enclosing function's local
variables, plain or `$script:`-qualified.** Every one of them reads back
as `$null` inside that closure — only actual scriptblock **parameters**
survive. Confirmed empirically: a plain local variable read directly in
the Add_Click body (not inside any nested closure) resolves correctly;
the *same* variable read from inside a `.GetNewClosure()`'d block built
directly inside that same Add_Click body reads as `$null`. This is why
`$continueAfterDO`/`$continueAfterItem4` (and `$onDODone`/`$onLangDone`,
both built directly in the Add_Click body too) crashed on `$t1`/`$t2` and
every other outer control (`$cb5`-`$cb9`, `$tbPw1`/`$tbPw2`/`$cbUser7`/
`$localUsers7`/`$cbForceChange7`, `$cbTZ`/`$cbSyncNtp`, `$rbHk1`-`3`,
`$rbWuOn`, `$wingetOk`/`$tbOutput8`/`$lblStatus8`) the instant any one of
them was checked — item 7 just happened to be the one a real user hit.

**Also confirmed empirically, and this is the actual fix**: a
`.GetNewClosure()` call made from inside a **normal PowerShell function
call** (not the raw Add_Click delegate itself) captures correctly, every
time — including a *second*-level `.GetNewClosure()` built inside a
scriptblock that itself only has explicit parameters (no broken ambient
capture) and was invoked via `&` from inside the delegate. So the general
fix is a **factory-function pattern**: every continuation/completion
scriptblock that used to be built inline in `$t1.BtnApply.Add_Click`/
`$t2.BtnApply.Add_Click` (`$continueAfterDO`, `$continueAfterItem4`,
`$onDODone`, `$onLangDone`) is now built by a dedicated factory function
(`New-Tab2Continuation`, `New-Tab1Continuation`, `New-DOCompleteHandler`,
`New-LangCompleteHandler`) that takes every needed control as an explicit
parameter (bundled into one `$tab2Ctx`/`$tab1Ctx` context object per tab,
built once as a plain assignment — not inside any closure — right after
all the tab's controls exist) and returns the `.GetNewClosure()`'d
scriptblock from its own ordinary function-call frame. `$onWingetDone`
(nested *inside* `New-Tab2Continuation`'s returned scriptblock, itself
invoked via `&` rather than as a raw delegate) needed no extra treatment
beyond referencing `$Ctx`/the outer scriptblock's own parameters — that
nesting case is exactly the validated "works fine" case above. Both
`$t1.BtnApply.Add_Click`/`$t2.BtnApply.Add_Click` also got the same
top-level try/catch safety net the old `$btnOK` had (reset
`$batchState.Running`, re-enable `$dialogLock`, show a normal error
`MessageBox`) — lost in the same refactor, restored here.

**Do not go back to building any of these continuation/completion
scriptblocks inline, directly inside `$t1.BtnApply.Add_Click`/
`$t2.BtnApply.Add_Click`, reading outer controls as ambient closure
variables** — even a plain (non-`$script:`) local variable will read as
`$null` there, regardless of what this section's *previous* finding
implied was safe. Route every new control the Tab 1/Tab 2 Apply flow
needs to touch through `$tab1Ctx`/`$tab2Ctx` and a factory function
instead.

**Also fixed alongside this** (found while tracing the crash, a real,
separate, confirmed bug): item 7's password change **never actually
worked** — `Set-LocalAccountPassword`'s `-Password` parameter is
`[securestring]`, but the call site passed `$tbPw1.Text` (a plain
`[string]`) directly, which always throws a parameter-binding conversion
error (`Cannot convert ... to type "System.Security.SecureString"`),
silently caught and reported as a generic "รหัสผ่าน: Cannot convert..."
line in the Apply summary. Fixed by converting explicitly first:
`ConvertTo-SecureString -String $Ctx.TbPw1.Text -AsPlainText -Force`
before calling `Set-LocalAccountPassword`. Don't pass a plain string to
that parameter again.

**A follow-up audit of the whole file (prompted by the crash above) found
three more call sites invoking a function name that doesn't exist**,
each silently caught by that item's own try/catch and reported as a
generic error line — meaning these items never actually applied anything
on a real machine, only reported failure, easy to miss in a busy Apply
summary:
- Item 5 (Hotkey): called `Set-InputHotkey`, but the real function is
  `Set-InputHotkeyCode` (defined near `Get-InputHotkeyCode`). Fixed to
  call the real name.
- Item 6 (Time Zone): called `Set-TimeZoneById`, which was never
  defined — the real function is `Set-CurrentTimeZoneId`. Fixed to call
  the real name.
- Item 4 (Display Language, "add Thai to the list" step only — the
  install-a-new-pack path via `Start-LanguagePackJob`/`Install-Language`
  was unaffected): called `Add-UiLanguage`, which was never a real
  cmdlet or a function defined anywhere in this file. Fixed to do what
  the comment already claimed was happening — `Get-WinUserLanguageList`,
  `.Add('th-TH')`, `Set-WinUserLanguageList -LanguageList ... -Force`.
  This one only broke on a machine that didn't already have Thai in its
  language list, which is why it likely went unnoticed in testing.

When adding or renaming a helper function in this file, grep the whole
file for the old AND new name before considering the rename done —
`Set-InputHotkeyCode`/`Set-CurrentTimeZoneId` prove a call site can go
stale silently for a long time since the failure is caught and merely
shown as a vague error message, not a crash.

## UI redesign (collector .exe): WinForms → WPF, phase by phase

### Status checkpoint (2026-07-30) — read this first when resuming

**Not committed yet.** Everything below is uncommitted working-tree
changes on top of `48e7e93` — `CLAUDE.md` and `client/ITAssetSync.ps1`
only. Review the diff before committing; nothing has been split into
separate commits per logical change yet.

**Done this session, in order:**

1. **Fixed a real production crash** in `Show-SystemSettingsDialog`
   (Windows Config dialog): ticking item 7 (password change) and clicking
   Apply threw an unhandled `System.Management.Automation.RuntimeException`
   ("The property 'Text' cannot be found on this object") that froze the
   whole dialog. Root cause and fix are fully written up under "Apply flow
   hardening" → "2-tab redesign reintroduced this bug in a worse form" —
   short version: `.GetNewClosure()` called *directly* inside an
   `Add_Click` body captures nothing from the enclosing scope; fixed via a
   factory-function pattern (`New-Tab2Continuation` etc.).
2. **Full-file audit** turned up three more items that silently never
   worked (function-name typos, each caught by its own try/catch and
   reported as a vague error, easy to miss): item 5 (`Set-InputHotkey` →
   `Set-InputHotkeyCode`), item 6 (`Set-TimeZoneById` →
   `Set-CurrentTimeZoneId`), item 4's "add a new language" path
   (`Add-UiLanguage`, never a real function → real
   `Get/Set-WinUserLanguageList` calls). All three fixed. No other
   `.GetNewClosure()`-in-delegate instances found elsewhere in the file.
3. **UI redesign kicked off** (user-requested, explicit decision to move
   off WinForms onto WPF — see the rationale in the paragraph below).
   Style direction: flat blue/white, business-appropriate (user's choice
   over a "modern card + shadow + rounded" option and a dark-mode-first
   option).
   - **Phase 1 — done**: shared design system
     (`$script:WpfDesignSystemXaml` + `New-DesignedWindow`) plus
     `Show-ServerSetupDialog`, `Show-LoginDialog`, and
     `Show-RestartPrompt`/`Show-LogoutPrompt` (factored into one shared
     `Show-CountdownConfirmDialog`). Smoke-tested headless (auto-Escape /
     auto-Enter with mocked network calls) — all pass.
   - **Phase 2 — done**: `Show-MainWindow` rebuilt in WPF. Two real bugs
     found and fixed during this phase — see "Don't write `--` ... inside
     an XML comment" and "Don't read a WPF `DatePicker.SelectedDate` ...
     via `.Value`" under "Things to NOT do". Smoke-tested (window builds
     and shows with mocked employee/department/AV data, no exceptions);
     a live interactive preview was launched for the user with fake data
     to visually check (not yet confirmed liked/disliked in this
     session).
   - **Phase 3 — done**: `Show-SystemSettingsDialog` rebuilt in WPF —
     `TabControl` with two `TabItem`s ("ต้องรีสตาร์ทเครื่อง" / "ไม่ต้อง
     รีสตาร์ทเครื่อง"), each a card-per-item `StackPanel` inside a `ScrollViewer`
     over its own shared bottom Apply bar (status `TextBlock` +
     `ProgressBar` + "เปิดใหม่แบบ Administrator"/Cancel/Apply buttons),
     plus an overall version/admin-status footer. `Start-DOModeJob`/
     `Start-LanguagePackJob`/`Start-WingetJob` now take WPF
     `ProgressBar`/`TextBlock`/`TextBox` parameters and poll via
     `System.Windows.Threading.DispatcherTimer` instead of
     `System.Windows.Forms.Timer` (the Runspace/`BeginInvoke` half of each
     job was already UI-framework-agnostic and is unchanged) —
     `DispatcherTimer` has no `Dispose()` method, unlike `Forms.Timer`, so
     every former `$timer.Dispose()` call was dropped, not translated.
     `Start-WingetJob`'s `-ButtonsToDisable` now toggles `.IsEnabled`
     instead of `.Enabled` (still typed loosely as `[object[]]` since it's
     WPF-only content now). The factory-function pattern
     (`New-Tab2Continuation`/`New-Tab1Continuation`/
     `New-DOCompleteHandler`/`New-LangCompleteHandler`) carried over
     unchanged in shape, just with WPF property names
     (`.IsChecked`/`.IsEnabled`/`.IsIndeterminate` instead of
     `.Checked`/`.Enabled`/`.Style='Marquee'`) — confirmed still
     necessary: a `.GetNewClosure()` built directly inside a WPF
     `Add_Click` body is exactly as broken as the WinForms case (see "The
     `.GetNewClosure()`-inside-a-delegate bug applies here too").
     RadioButtons use an explicit `GroupName` per group (`grpLocale`/
     `grpDispLang`/`grpDO`/`grpHotkey`/`grpWU`) rather than relying on
     WPF's implicit same-parent grouping, since nesting depth varies
     across the item cards. Item 7's "แสดง/ซ่อน" password toggle has no
     direct WPF equivalent (`PasswordBox` has no plain-text display mode)
     — implemented as a `PasswordBox`/`TextBox` pair per field with only
     one `Visible` at a time, toggled by the show/hide button (copying
     `.Password`/`.Text` across on each toggle) and read at Apply time via
     a new script-scoped `Get-PasswordFieldText` helper (kept at script
     scope rather than nested in the dialog, for the same closure-safety
     reason as every other nested-function risk documented above).
     **Three pre-existing bugs found and fixed while porting** (none
     introduced by this rewrite): (1) item 2's Apply call site passed a
     nonexistent `-TargetMode` parameter to `Start-DOModeJob` (whose real
     parameter is `-ModeName`, an `Internet`/`CdnOnly` string) and never
     passed `-ProgressBar`/`-StatusLabel` at all — ticking item 2 and
     clicking Apply would have thrown a parameter-binding error; (2) item
     3's Apply handler called `Set-SystemLocale`, which was never a real
     cmdlet (only `Set-WinSystemLocale` exists, already wrapped by the
     existing `Set-SystemLocaleName` helper this same dialog's Get-side
     already used) — same class of typo'd-cmdlet bug as the
     `Set-InputHotkey`/`Set-TimeZoneById`/`Add-UiLanguage` ones fixed
     earlier this session, confirmed via `Get-Command`; (3) item 1's
     Apply handler validated the new computer name with its own inline
     regex instead of calling the already-defined `Test-ValidComputerName`
     — missing that function's all-digit and leading/trailing-hyphen
     rejections. All three fixed in the WPF version.
     **Tested headless**: the whole file loads (`ParseFile`/dot-source
     with explicit UTF-8 decode) with no syntax errors; the dialog builds
     and shows with no exceptions in both `elevated=$true` and
     `elevated=$false` (mocked `Test-IsElevated`) states; every one of the
     9 checkboxes (`cb1`-`cb9`) was toggled checked → unchecked from
     outside via `Dispatcher.Invoke` + `FindName` with no exceptions
     (exercises every item's enable/disable wiring); the password
     show/hide toggle was exercised both directions. Deliberately **not**
     tested: actually clicking an Apply button (would run real `Set-*`
     system-modifying commands — `Rename-Computer`, `Set-TimeZone`,
     `Set-LocalUser`, etc. — against this real dev machine) or the three
     async jobs actually running — same real-machine-safety reasoning as
     `test-syssettings.ps1` staying read-only.

**Real `.exe` build + launch, done same session as Phase 3:**

- App icon swapped: the old `settings.ico`/`settings.png` at the repo
  root had already been deleted (by the user, in parallel, replacing the
  branding — not something this session touched) and a new
  `setting.ico` (singular) added. Renamed `setting.ico` → `settings.ico`
  (matching the filename `client/build.ps1`/CLAUDE.md already document —
  no code change needed) rather than updating `build.ps1` to look for a
  different filename.
- **Found and fixed a real `build.ps1` bug while rebuilding**: the
  `finally` block's `Remove-Item $tempPs1` raced a file lock ps2exe
  (confirmed genuinely v1.0.18 despite printing the stale "PS2EXE-GUI
  v0.5.0.34" banner text baked into that module version's own source —
  not actually the old broken build) still held on the temp file for a
  moment after `Invoke-PS2EXE` returned, throwing "Cannot remove item...
  being used by another process" and leaving `_ITAssetSync.build.ps1`
  (gitignored, but holds the **real API token in cleartext**) sitting on
  disk. Fixed with a short retry loop (5× / 500ms) around the delete,
  with a loud warning if it still can't be removed after that — confirmed
  fixed by rebuilding again immediately after, clean run, no leftover file.
- **Rebuilt `client/output/ITAssetSync.exe`** with the real production
  `client/config.json` (already filled in: real `webAppUrl`
  `https://it-tools.bitsoft.app/exec`, real token, real server-signing
  public key) — confirmed the embedded config actually round-tripped
  (searched the compiled binary's bytes: the `##CONFIG_B64##` marker is
  gone, a distinctive fragment of the real base64 config is present) and
  confirmed the new icon is actually embedded (extracted the compiled
  exe's icon via `System.Drawing.Icon`, matches the new artwork, not a
  default/missing icon).
- **Real end-to-end launch test against the live production backend** —
  launched the actual compiled `.exe` (not dev-mode dot-sourcing): it
  passed `Test-ServerAuthentic`'s real RSA signature check against the
  real deployed backend (proving this build's embedded public key
  matches the real private key currently live on production), found a
  still-valid cached `session.json` next to the exe from a prior test
  session and skipped straight to `Show-MainWindow` (Bearer session
  restore working correctly), pulled real `getOptions`/`getAsset` data
  from production, and rendered correctly — screenshot-verified: new
  icon showing in the title bar/taskbar, correct v4.8 version string,
  fields correctly locked (this test machine's asset already has a real
  owner on file, so the whole form was correctly disabled per that
  existing rule), DatePicker/ComboBox/Button styling all rendering as
  designed. Closed via a real `WM_CLOSE` to the window (not a hard kill)
  to exercise the normal close path — exited cleanly. **Did not** click
  "ส่งข้อมูล" (Submit) — it was correctly disabled anyway (existing
  owner), and regardless this session never intentionally exercises a
  real mutating call against production.

**Further real-machine verification, same session:**

- **Fresh-login flow, for real**: copied the compiled `.exe` to an
  isolated temp folder (no adjacent `session.json`, so no cached-session
  shortcut) and launched it. Confirmed `Show-LoginDialog` renders
  correctly against the *real* production backend — title bar shows the
  new icon, "เชื่อมต่อ: https://it-tools.bitsoft.app" status line,
  username/password fields, "เปลี่ยน URL ของเซิร์ฟเวอร์" link, all
  styled per the design system. Closed via the dialog's own Cancel path
  (not a hard kill) and confirmed the whole app exits instead of falling
  through to the main window — matches the documented "login is
  mandatory" behavior for real. Didn't attempt an actual login (no real
  credentials to test with safely from here).
- **Window resize / responsive layout, for real**: relaunched the real
  `.exe` (cached session → straight to `Show-MainWindow`) and resized its
  real window via `MoveWindow` across three sizes — 540×560 (the declared
  `MinWidth`/`MinHeight` floor), 900×900, and 1300×1000 — capturing each
  with `PrintWindow` (works even when the window isn't the foreground/on
  a secondary monitor, which is where it happened to render this time).
  All three held up: at the floor size the `ScrollViewer` scrolls with no
  clipped controls and the bottom button row still fits un-wrapped; at
  medium/wide sizes the `StackPanel MaxWidth="760"` correctly caps the
  form's width and centers it instead of stretching fields absurdly wide,
  and the disabled "ส่งข้อมูล" button visibly renders at the `Btn.Base`
  style's 0.45-opacity disabled trigger. This is the core thing the whole
  WinForms→WPF migration set out to fix (the old UI had zero
  `Anchor`/layout-manager usage at all) — confirmed working across a
  window-size range on this real display. Not yet tested: an actual
  different-DPI-scaled monitor (this machine's available displays are
  all the same scaling), which would need separate hardware to check.
- **Item 5 (hotkey) — real Apply click, attempted and only partially
  completed.** Tried hard to fully automate a real mouse click on the
  compiled dialog's Apply button (SendInput at the button's actual screen
  coordinates, after switching to Tab 2 and forcing layout) but hit a
  genuine, reproducible PowerShell/WPF cross-thread automation deadlock
  along the way, isolated and confirmed via a minimal repro: **a
  scriptblock invoked via `Dispatcher.Invoke()` from a different
  Runspace's thread deadlocks if it uses a PowerShell *pipeline* cmdlet
  (`Where-Object`, `Select-Object`, etc.)** — those need the runspace's
  pipeline-execution engine, which isn't available from the thread the
  action actually runs on (the calling background thread is itself
  blocked inside that same `Invoke` call). Plain language constructs
  (`foreach`/`if`, property access, method calls, non-piped single
  cmdlets like `New-Object`) don't hit this and run fine — useful to know
  for any future WPF UI-automation test in this repo, not just this one.
  Fixing that unblocked the harness, but a further, still-unresolved race
  (the dialog's own construction — real `Get-AllTimeZones`/
  `Get-LocalAccountsList`/`Test-WingetAvailable`/etc. calls — apparently
  taking longer than expected before `ShowDialog()`'s message pump starts
  actually draining queued `Dispatcher.Invoke` calls) meant the automated
  click still didn't reliably land in the time available this session.
  Given the effort already sunk was disproportionate to what's actually a
  test-harness limitation (not evidence of an app bug — a real user click
  runs natively on the UI thread and never hits any of this), settled for
  verifying the **exact function `Show-SystemSettingsDialog`'s Apply
  handler calls for item 5** directly instead:
  `Set-InputHotkeyCode -Code '2'` then back to `'4'`, both confirmed via
  `Get-InputHotkeyCode` round-tripping correctly on this real machine.
  Combined with the dialog's own headless build/toggle verification from
  the Phase 3 write-up above (checkbox wiring, closures, no exceptions),
  this is strong but not 100%-identical evidence to an actual button
  click — flagging the gap honestly rather than claiming more than was
  verified.
- Items 2 (Delivery Optimization) and 6 (Time Zone) need `$elevated =
  $true` to even enable their checkboxes, and this session has no way to
  click through a real UAC consent prompt (it runs on the secure desktop,
  isolated from any input this session can send) — confirmed the current
  shell is not elevated. Not attempted for this reason, not because
  they're considered unsafe like items 1/7/8/9/10.

**Next steps — still open (deliberately not attempted this session, needs
a human at a real/disposable machine):**

- Actually click through each of the 10 Windows Config items' Apply flow
  in the compiled `.exe` while elevated (ideally on a disposable/VM
  machine, given several are genuinely hard to reverse — rename, locale,
  time zone, Windows Update, local account password) and confirm the two
  async jobs (item 4 language pack, item 8 winget) still stream live
  progress correctly under real `DispatcherTimer` polling. Everything
  validated so far for this dialog is headless (build/toggle/close, no
  Apply click, no elevation) — see the Phase 3 write-up above for why.
  Deliberately not attempted from this session even on request to "do
  what's doable next" — several of these items (local account password,
  Windows Update, computer rename, SmartCleanAI's third-party script) are
  hard/impossible to cleanly reverse and this session has no
  disposable/VM machine to run them on instead of the real one.
- Real different-DPI-scaled monitor check (see above) — needs hardware
  this session doesn't have access to.
- Optional polish, only if the user asks for it later: a full custom
  `ControlTemplate` re-skin for `ComboBox`/`DatePicker` (currently "light
  touch" property-only styling, see "UI redesign" → `Show-MainWindow`
  specifics); dark mode (explicitly not requested — user picked the flat
  blue/white option only).

### v4.8 field bug report — Tab 2 ("ไม่ต้องรีสตาร์ทเครื่อง") completely broken

**Reported 2026-08-01** from a real user running the deployed v4.8
`ITAssetSync.exe` (WinForms build, commit `48e7e93`). Clicking Apply on
Tab 2 ("ไม่ต้องรีสตาร์ทเครื่อง") threw an unhandled
`System.Management.Automation.RuntimeException: The property 'Text'
cannot be found on this object` — confirmed by the full stack trace
(terminates at `System.Windows.Forms.Button.OnMouseUp` →
`ScriptBlock.InvokeAsDelegateHelper`, i.e. the WinForms Apply button's
Click handler). Investigation found **two separate bugs**, both present
in the WinForms v4.8 code and both already fixed in the current v5.0
WPF code — no new code changes needed, just a rebuild + redeploy.

**Bug 1: `Start-DOModeJob` called with wrong/missing parameters
(causes the crash)**

v4.8 line 2844 of `Show-SystemSettingsDialog`'s Tab 2 Apply handler:
```powershell
# v4.8 — WRONG: -TargetMode doesn't exist, -ProgressBar/-StatusLabel missing
$batchState.DOJob = Start-DOModeJob -TargetMode $targetDO -OnComplete $onDODone
```

`Start-DOModeJob`'s real signature is:
```powershell
param(
    [string]$ModeName,                            # expects 'CdnOnly'/'Internet'
    [System.Windows.Forms.ProgressBar]$ProgressBar, # NOT passed → $null
    [System.Windows.Forms.Label]$StatusLabel,       # NOT passed → $null
    [scriptblock]$OnComplete
)
```

Three problems:
1. `-TargetMode` is not a recognized parameter name — the real name is
   `-ModeName`. PowerShell silently treats `-TargetMode $targetDO` as
   positional binding: `$targetDO` (an int `0` or `3`) goes into
   `$ModeName` as a string. The DO module's `Set-DODownloadMode` then
   receives `"0"` or `"3"` instead of `"CdnOnly"` or `"Internet"` — it
   might still work by luck on some builds, but it's semantically wrong.
2. `-ProgressBar` is never passed → `$ProgressBar` = `$null` inside the
   function → line 1738 `$ProgressBar.Style = 'Blocks'` fails.
3. `-StatusLabel` is never passed → `$StatusLabel` = `$null` → **line
   1737 `$StatusLabel.Text = '...'` throws "The property 'Text' cannot
   be found on this object"** — this is the exact error the user saw.

This crash is triggered **only when cb2 (Delivery Optimization) is
ticked**. If cb2 is unticked, `Start-DOModeJob` is never called and
this specific crash doesn't happen — but Bug 2 below means the other
items still don't work.

Fixed in v5.0 (line 3202):
```powershell
# v5.0 — CORRECT: right parameter names, all parameters passed
Start-DOModeJob -ModeName $targetDOName -ProgressBar $t2Progress `
    -StatusLabel $t2Status -OnComplete $onDODone
```

**Bug 2: `.GetNewClosure()` inside `Add_Click` delegate captures nothing
(silently skips all items 5–9)**

The continuation scriptblock `$continueAfterDO` — which handles items
5 (hotkey), 6 (timezone), 7 (password), 8 (winget), and 9 (Windows
Update) — is built with `.GetNewClosure()` directly inside the
`$t2.BtnApply.Add_Click({...})` body (v4.8 line 2757–2825). This is
exactly the documented `.GetNewClosure()`-inside-a-delegate bug (see
"2-tab redesign reintroduced this bug" above): the closure captures
**no** outer variables at all.

Result: inside `$continueAfterDO`, all checkbox variables are `$null`:
- `$cb5.Checked` → `$null.Checked` → `$null` → falsy → **item 5 skipped**
- `$cb6.Checked` → same → **item 6 skipped**
- `$cb7.Checked` → same → **item 7 skipped**
- `$cb8.Checked` → same → **item 8 skipped**
- `$cb9.Checked` → same → **item 9 skipped**

Every `if ($cbN.Checked)` evaluates to false, so the function falls
straight through to the "Done, no async job" block (line 2820–2824),
sets `$formRef.Tag` with empty `Applied`/`Errors` lists, and closes the
dialog. The user sees a brief Apply flash and then the dialog closes
with no success/error summary — **nothing was actually applied**, but
no error is shown either.

This affects both paths:
- cb2 ticked → Bug 1 crashes before reaching `$continueAfterDO`
- cb2 NOT ticked → `$continueAfterDO` is called directly (line 2848)
  but silently skips everything

Fixed in v5.0 via the factory-function pattern (`New-Tab2Continuation`):
every control is passed explicitly through `$tab2Ctx` (a context
object), and `.GetNewClosure()` is called from inside the factory
function's own call frame, not inside the `Add_Click` delegate.

**Per-item status summary (v4.8 deployed → v5.0 current code):**

| Item | Feature                        | v4.8 status      | v5.0 status |
|------|--------------------------------|-------------------|-------------|
| 2    | Delivery Optimization          | ❌ CRASH           | ✅ Fixed     |
| 5    | Switch Input Language Hotkey   | ❌ Silently skips  | ✅ Fixed     |
| 6    | Time Zone                      | ❌ Silently skips  | ✅ Fixed     |
| 7    | Local account password         | ❌ Silently skips  | ✅ Fixed     |
| 8    | Winget update                  | ❌ Silently skips  | ✅ Fixed     |
| 9    | Windows Update on/off          | ❌ Silently skips  | ✅ Fixed     |
| 10   | SmartCleanAI                   | ✅ Works (own btn) | ✅ Works     |

Item 10 (SmartCleanAI) is unaffected because it has its own standalone
`$btnSmartClean.Add_Click` handler that runs immediately on click — it
never goes through `$continueAfterDO` or the shared Apply flow.

**Pre-build verification checklist (v5.0):**

Before building the new `.exe`, manually verify these in the current
`ITAssetSync.ps1`:
1. `Start-DOModeJob` call (around line 3202): confirm parameters are
   `-ModeName` / `-ProgressBar` / `-StatusLabel` / `-OnComplete` (not
   `-TargetMode`, and all four are present)
2. `$continueAfterDO` is built via `New-Tab2Continuation -Ctx $tab2Ctx`
   (factory function), not inline `.GetNewClosure()` inside `Add_Click`
3. `$tab2Ctx` (around line 3011) includes: `Cb5`, `Cb6`, `Cb7`, `Cb8`,
   `Cb9`, `RbHk1`–`RbHk3`, `CbTZ`, `TZMap`, `CbSyncNtp`, `PwBox1`,
   `TxtBox1`, `PwBox2`, `TxtBox2`, `CbUser7`, `LocalUsers7`,
   `CbForceChange7`, `RbWuOn`, `WingetOk`, `TbOutput8`, `LblStatus8`
4. Inside `New-Tab2Continuation`, items 5–9 reference `$Ctx.CbN.IsChecked`
   (not bare `$cbN.Checked`)
5. `Set-InputHotkeyCode` (not `Set-InputHotkey`) — item 5
6. `Set-CurrentTimeZoneId` (not `Set-TimeZoneById`) — item 6
7. Item 7 password: uses `Get-PasswordFieldText` + `ConvertTo-SecureString`,
   not bare `$tbPw1.Text`

The collector's UI is being redesigned for a modern, flat blue/white look
that's actually responsive across resolutions/DPI — audited and found the
old WinForms UI used **zero** `Anchor`/`TableLayoutPanel`/`FlowLayoutPanel`/
DPI-scaling anywhere, 100% hardcoded pixel `Point`/`Size` positions, which
is why it looked fine at one resolution and broken at another. Decision
(explicit, discussed with the user): migrate to WPF rather than
"modernize WinForms in place" — WPF's device-independent units give real
DPI correctness for free, `Grid`/`Star`-sizing gives real adaptive reflow,
and `Style`/`ControlTemplate` give an actual shared design system, none of
which WinForms does natively without a lot of fragile owner-draw code that
still wouldn't look as polished. Business logic (Get-SystemInfo,
Invoke-WebApp, every `Set-*`/`Test-*`/`Start-*Job` function) is UI-agnostic
and untouched by this migration — only the presentation layer changes,
window by window. WinForms and WPF coexist fine on the same STA thread as
long as windows are only ever shown modally and sequentially (never
nested/embedded in each other) — confirmed still works after this file
started mixing both.

**Migrated so far (all of it — the redesign is code-complete)**:
`Show-ServerSetupDialog`, `Show-LoginDialog`,
`Show-RestartPrompt`/`Show-LogoutPrompt` (the last two now share one
factored-out `Show-CountdownConfirmDialog` helper instead of two
near-duplicate control trees — see below), `Show-MainWindow`, and
`Show-SystemSettingsDialog` (the largest one — 10 settings items across 2
tabs, plus the async Runspace/`DispatcherTimer` job pattern — see the
Phase 3 write-up in "Status checkpoint" above). No more WinForms `Form`s
remain anywhere in this file — `System.Windows.Forms` is still loaded and
used for `MessageBox`/`InputBox` (no WPF equivalent adopted for those, by
design — see every WPF dialog's `[System.Windows.Forms.MessageBox]::Show`
calls) and for `Screen`/`Cursor` if referenced elsewhere, but every actual
window/dialog shown to the user is WPF now. Every migrated function keeps
its exact original signature and return value, so no caller (entry point,
`Ensure-LoggedIn`, `Show-SystemSettingsDialog`'s restart/logout calls)
needed to change.

### `Show-MainWindow` specifics

The old `$script:y` manual pixel-position bookkeeping and the
"toggle-button + shift every control below it by a hardcoded pixel
amount" hack for the collapsible PC-info section are both gone entirely —
replaced by a `StackPanel`-in-`ScrollViewer` layout and a native WPF
`Expander` (`Section.Expander` style), which handle both concerns for
free. A few WinForms features have no exact WPF equivalent and were
reimplemented manually rather than skipped:

- **Employee-name and email autocomplete** (`AutoCompleteMode.SuggestAppend`
  in WinForms) has no built-in WPF equivalent for an editable `ComboBox`
  or a `TextBox`. Reimplemented manually: a `TextChanged` handler finds
  the first matching entry by prefix and sets `.Text` to the full match
  with the added suffix selected (so typing continues to overwrite it,
  tabbing away keeps it) — same UX as before. For `$cbUser` (an editable
  `ComboBox`), the handler is attached via
  `AddHandler([TextBoxBase]::TextChangedEvent, ...)` rather than a normal
  `Add_TextChanged`, since an editable `ComboBox` has no such event of its
  own — the event bubbles up from its internal `PART_EditableTextBox`
  (confirmed by testing) and a plain `AddHandler` on the `ComboBox` itself
  catches it. Both handlers use the same "guard flag + skip on the
  synthetic re-entrant TextChanged" pattern `$script:emailUpdating`
  already used for the pre-existing '@'-domain-append behavior, now
  renamed `$script:userAutoUpdating` / kept as `$script:emailUpdating` for
  the two respective fields — don't remove either guard, or setting
  `.Text` to complete the suggestion re-triggers the same handler
  recursively.
- **`DateTimePicker` → `DatePicker`, `CheckBox.Checked`/`CheckedChanged` →
  `IsChecked`/`Checked`+`Unchecked`.** WPF's `CheckBox` has no single
  `CheckedChanged`-equivalent event — `Checked` and `Unchecked` fire
  separately, both in response to `IsChecked` changing for *any* reason
  (user click or programmatic set), unlike `Click` (interaction only) —
  confirmed by testing that `Click` does **not** fire when `IsChecked` is
  set from code, so `Checked`/`Unchecked` (wired to the same handler
  scriptblock in both cases) is the correct equivalent, not `Click`.
- **`DatePicker`'s default display format follows the OS locale** rather
  than the WinForms version's explicit `dd/MM/yyyy` `CustomFormat` — WPF's
  `DatePicker` has no direct custom-format-string property. Not a
  functional regression (the submitted payload format is unaffected,
  still built explicitly via `.ToString('yyyy-MM-dd')`), just a cosmetic
  difference worth knowing about; a custom format would need a
  `TextBox`-in-`Popup` reimplementation of `DatePicker` if ever wanted.
- **`ComboBox`/`DatePicker`/`CheckBox` got "light touch" styling only**
  (colors, spacing, typography via plain `Setter`s), not a full
  `ControlTemplate` re-skin — see the `Input.ComboBox`/`Input.DatePicker`/
  `Input.CheckBox` style comments. Their native WPF chrome is already
  reasonably flat; a fully custom popup/glyph re-skin is a nice-to-have
  for a later polish pass, not required to read as "modern" next to the
  fully re-templated `TextBox`/`Button`/`Card`.

### Design system (`$script:WpfDesignSystemXaml` + `New-DesignedWindow`)

One shared XAML fragment — colors (`Brush.*`), typography (`Text.*`
TextBlock styles), `Input.TextBox`/`Input.PasswordBox` (rounded,
focus-highlighted via a custom `ControlTemplate`), `Btn.Primary`/
`Btn.Secondary`/`Btn.Danger`/`Btn.Link` (rounded, hover/pressed/disabled
via opacity triggers on one shared `Btn.Base` template), and `Card` (a
`Border` style with `CornerRadius`, subtle `DropShadowEffect` — the one
visual container every dialog's content sits inside). Palette: flat
blue-on-white business look, requested by the user over "modern
glassmorphism" or a dark-mode-first design.

- **Every WPF window in this file must be built through
  `New-DesignedWindow -WindowXaml $xaml`, never a raw
  `[Windows.Markup.XamlReader]::Parse(...)` call** — the function textually
  splices `$script:WpfDesignSystemXaml` into a literal
  `<!--DESIGN_SYSTEM-->` placeholder comment that must sit inside the
  window's own `<Window.Resources>` block, then parses the result. This
  has to happen **before** parsing, not after — `StaticResource` lookups
  resolve during `XamlReader.Parse()` itself, so attaching a shared
  `ResourceDictionary` via `Window.Resources.MergedDictionaries.Add(...)`
  *after* parsing would be too late for any `StaticResource` reference in
  that window's own markup (would need `DynamicResource` everywhere
  instead, deferring resolution to first render — the splice approach
  avoids that tradeoff entirely and keeps every style reference a plain,
  fast `StaticResource`).
- A style/palette change in one place (`$script:WpfDesignSystemXaml`)
  reaches every window built after it without touching each window's own
  XAML — that's the actual point of factoring it out at all.
- **`TextBox` and `PasswordBox` get separate, near-identical `Style`
  entries** (`Input.TextBox` / `Input.PasswordBox`) rather than one shared
  style via `BasedOn` + `TargetType="Control"` — kept deliberately
  explicit/duplicated for clarity over cleverness on the first pass; both
  templates need a `PART_ContentHost`-named element (the real template
  part name both controls expect for their text-editing surface).
- **Every input-producing style (`Input.TextBox`, `Input.PasswordBox`,
  `Input.ComboBox`, `Input.DatePicker`, `Input.CheckBox`,
  `Input.RadioButton`) must set `Foreground` explicitly** — this was a
  real production bug, reported by the user with real screenshots:
  typed text in the Login and Server Setup dialogs' fields was
  completely invisible on a machine with Windows set to Dark mode.
  `Foreground` is an inherited WPF property; none of these styles
  originally set it, so it fell through to the ambient/system default —
  which resolves to a light/white color when Windows is in Dark mode,
  rendering invisible against these controls' hardcoded `White`
  `Background`. Fixed by adding an explicit
  `Foreground="{StaticResource Brush.TextPrimary}"` `Setter` to every one
  of them (added `Input.RadioButton` as a new style for this, since
  `Input.CheckBox`'s `TargetType="CheckBox"` can't apply to a
  `RadioButton` — every `RadioButton` in `Show-SystemSettingsDialog` now
  uses it instead of inline `FontFamily`/`FontSize`). Also fixed the same
  gap in `Add-WpfReadOnlyRow` (`Show-MainWindow`'s PC-info panel values,
  built in code-behind, not XAML) — its label `TextBlock` already set an
  explicit `Foreground`, but the value `TextBlock` next to it didn't.
  **Verified empirically, not just by code review**: temporarily flipped
  this dev machine's own `AppsUseLightTheme` registry value to simulate
  Dark mode (restored immediately after in a `finally` block), built the
  real `Show-LoginDialog`, and read `tbUser`/`tbPass`'s actual resolved
  `.Foreground` value via `Dispatcher.Invoke` from another thread — both
  now report `#FF1F2430` (`Brush.TextPrimary`) instead of a
  theme-dependent value. **Don't add a new `TextBox`/`ComboBox`/etc.
  style to the design system without an explicit `Foreground` Setter** —
  relying on inheritance here is exactly what caused this bug.
- **`Input.TextBox`/`Input.PasswordBox` also need `MinHeight`, not
  `Height`, on the Style** — a second, separate, genuinely reproducible
  WPF layout bug found *after* the Foreground fix above, when the user
  reported the fields were still unreadable on the actual rebuilt `.exe`.
  The `.Foreground` property check that "verified" the fix above never
  caught it, because it's a real-text-rendering bug, not a color bug: a
  plain `Setter Property="Height"` combined with a `Setter
  Property="Padding"`, on a `Style` that *also* supplies a custom
  `Template` referencing `{TemplateBinding Padding}`, makes the internal
  `TextBoxView` render real typed/keystroke input (confirmed with both
  `SendKeys` and UI Automation's `ValuePattern.SetValue`, not just a
  `.Text =` assignment in code — that path renders fine and doesn't
  reproduce this at all) at a tiny, near-illegible scale clipped in the
  corner of the box instead of properly filling the padded area.
  Isolated via a minimal standalone repro (outside this file, both
  interpreted and `ps2exe`-compiled — same result either way, so it's not
  a ps2exe-specific artifact): removing *either* the `Height` Setter or
  the `Padding` Setter alone made it go away; changing `Height="36"` to
  `MinHeight="36"` fixes it while the box still renders a consistent
  ~36px tall in practice. Confirmed with a real screenshot of the actual
  rebuilt `.exe`, real simulated keystrokes, under simulated Dark mode:
  typed text is now fully legible. **Don't change `Input.TextBox`'s or
  `Input.PasswordBox`'s `MinHeight` Setter back to `Height`** without
  re-testing with *real keystroke input* into the compiled `.exe` (not
  just a property-value check, and not just a `.Text =` assignment in a
  test script) — both of those pass fine even when this bug is present.
  `Input.ComboBox`/`Input.DatePicker` are not affected (no custom
  `Template` Setter on either, so `{TemplateBinding Padding}` never comes
  into play) and were deliberately left on `Height`.
- **Login dialog also got a "แสดง/ซ่อน" (show/hide) password toggle**,
  requested alongside the Dark-mode bug report — `PasswordBox` has no
  plain-text display mode (same WPF limitation documented for
  `Show-SystemSettingsDialog` item 7), so `tbPass`/`tbPassVisible` follow
  the exact same `PasswordBox`+`TextBox`-pair-with-one-`Visible`-at-a-time
  pattern already established there, reusing the same shared
  `Get-PasswordFieldText` helper to read whichever one is currently
  showing at submit time instead of `$tbPass.Password` directly.

### The `.GetNewClosure()`-inside-a-delegate bug applies here too

See "2-tab redesign reintroduced this bug" above — this is a PowerShell
scoping bug, not a WinForms one, so it applies identically to a WPF
`Button.Add_Click({...})`. None of the WPF dialogs built so far use
`.GetNewClosure()` at all — every handler is a plain scriptblock reading
outer variables (`$window`, `$tbUrl`, `$lblStatus`, etc.) directly, which
is the safe pattern (confirmed working throughout this whole file already,
for hundreds of other handlers). **The moment any future WPF dialog needs
a completion callback invoked from outside its own `ShowDialog()` call
stack** (e.g. a background job's `-OnComplete`, matching the
`Start-DOModeJob`/`Start-LanguagePackJob`/`Start-WingetJob` pattern used by
`Show-SystemSettingsDialog`) — that callback **must** be built via the
same factory-function pattern (explicit parameters, `.GetNewClosure()`
called from inside a normal function call, never directly inside the
`Add_Click` body) or it will silently read every captured variable as
`$null`, exactly like the item 7 crash did. `Show-CountdownConfirmDialog`
sidesteps this entirely for its own `$OnConfirm` — that's a plain
scriptblock **parameter** of the function (not built via `GetNewClosure()`
inside a delegate at all), so the Yes button's handler reading it directly
is already safe, same as every other direct-read handler in this file.

### `DispatcherTimer`, not `System.Windows.Forms.Timer`, for WPF countdowns

`Show-CountdownConfirmDialog` (backing both `Show-RestartPrompt` and
`Show-LogoutPrompt`) uses `System.Windows.Threading.DispatcherTimer` —
the WPF equivalent, ticking on the same UI-thread `Dispatcher` a WPF
window's message pump already runs on. **When `Show-SystemSettingsDialog`
eventually migrates to WPF, its `Start-DOModeJob`/`Start-LanguagePackJob`/
`Start-WingetJob` background-Runspace-plus-Timer-polling pattern (see
"Windows Config dialog" above) needs the same
`System.Windows.Forms.Timer` → `DispatcherTimer` swap** — the
Runspace/`BeginInvoke` half of that architecture is UI-framework-agnostic
and doesn't need to change, only the polling timer that drains it on the
UI thread does.

### `PasswordBox.Password`, not `.Text`

WPF's `PasswordBox` has no `Text` property (by design, so a stray binding
or debugger watch can't leak the value) — read it via `.Password`.
`Show-LoginDialog`'s login handler reads `$tbPass.Password`, not
`$tbPass.Text`; don't "fix" this back to `.Text`, it doesn't exist and
would throw a property-not-found error identical in shape to the item 7
crash, for an unrelated reason.

### Repo source stays BOM-less UTF-8 — dev-mode testing must decode explicitly

`client/ITAssetSync.ps1` has never had a UTF-8 BOM in the repo (confirmed
via `git show HEAD` — this is not a regression). `build.ps1` already
handles this correctly: it reads the source via
`[System.IO.File]::ReadAllText($srcPath, [Text.Encoding]::UTF8)` (explicit
UTF-8, bypassing the system's default codepage), injects the config, then
writes the **temp** file ps2exe actually compiles with an explicit UTF-8
BOM (`[System.Text.UTF8Encoding]::new($true)`) — so the shipped `.exe`
always has correctly-decoded Thai text regardless of the machine's locale.
Plain `. .\ITAssetSync.ps1` dot-sourcing (or any ad-hoc dev-mode test) does
**not** get this treatment and will mojibake every Thai string into
garbage that fails to parse — confirmed while building the WPF headless
smoke tests for this migration. Any future test harness that dot-sources
this file directly must read it the same explicit-UTF8 way first:
```powershell
$srcText = [System.IO.File]::ReadAllText($path, [System.Text.Encoding]::UTF8)
. ([scriptblock]::Create($srcText))
```
Don't add a BOM to the committed source file to "fix" this — that would
change what every other tool (git, editors) sees as the file's encoding
for no benefit, since `build.ps1` already handles the real compiled-output
path correctly on its own.

### Item 4 (Display Language): auto-install replaced by an "Add a language" button (2026-08-13)

**Real production report**: a tech ticked item 4 (`เพิ่ม Thai เข้ารายการ +
ติดตั้ง language pack`) and clicked Apply — the whole dialog hung with the
progress bar stuck partway and no way to recover short of killing the
process, even on this WPF build with `Start-LanguagePackJob`'s async
Runspace/DispatcherTimer job already in place (see "Windows Config
dialog" → item 4, and "Status checkpoint" → Phase 3, above — both
describe that async rewrite in detail; it evidently didn't fully close
the gap in the field). Two compounding problems made the automated path
a poor bet regardless of further debugging: a Feature-on-Demand language
pack downloads via Windows Update in the background, and if interrupted
(e.g. the machine is shut down mid-download) there is **no guarantee it
resumes and finishes on its own** the next time the machine boots — it
depends entirely on Windows Update's own retry schedule and network
state, so `Test-LanguagePackInstalled`'s 90-second post-install poll was
already implicitly admitting this by giving up rather than trusting it
to "just finish eventually." There's no reliable state to poll back to
and report 100% against.

**Fix**: item 4's automated install path is gone entirely. In its place,
a standalone **"Add a language"** button (`Btn.Primary`, blue — matches
what the user asked for) opens the real Windows Settings page directly
(`Start-Process 'ms-settings:regionlanguage'`), and an IT tech installs
the language pack themselves through Microsoft's own Settings UI — which
shows real download progress (unlike this dialog's old simulated
0→90%→100% fill) and is what Windows itself actually maintains. This
removes an entire class of fragile automation (MTA Runspace +
RPC_E_CHANGED_MODE avoidance + DISM polling) for one relatively rare
admin action. The two "set as display language" radios
(`rbDispSetTh`/`rbDispSetEn`, a fast synchronous
`Set-WinUILanguageOverride` call — assumes the language is *already*
installed, e.g. via the button above) are unchanged in behavior, just no
longer sharing a card with the removed "add + install" radio.

**Item 4 also moved from Tab 1 to Tab 2, and both tabs were relabeled**
(explicit user request): the tabs now read **"Need Restart"** /
**"Non Restart"** (English, same "why translate an internal/dev-facing
label" reasoning as "Auto Queue"/"Manual Queue" elsewhere in this file —
`ต้องรีสตาร์ทเครื่อง`/`ไม่ต้องรีสตาร์ทเครื่อง` are gone). Item 4 belongs in
"Non Restart" because it never actually needed a restart in the first
place — `Set-WinUILanguageOverride` only ever set `$needsLogout`, never
`$needsRestart` (the WPF port already had this right; only the *tab
placement* was wrong, inherited from the WinForms version where the
old — now-removed — auto-install path may have justified Tab 1). One
concrete side benefit of the move: item 4 is no longer coupled to
`$batchState.Running` the same way its old async job was — with the
install path gone, item 4 is now a plain synchronous branch inside
`New-Tab2Continuation`, so it can never block (or be blocked by) any
other ticked item's Apply run.

**Dead code removed as a result** (nothing left calling them):
`Start-LanguagePackJob`, `Test-LanguagePackInstalled`,
`New-LangCompleteHandler`, `New-Tab1Continuation` (Tab 1 is now just
items 1/3, both synchronous — no async-completion continuation is needed
there anymore), the `rbDispAdd` radio, `$tab1Ctx`/`$t1`, and
`$batchState.LangJob`. Tab 1's Apply handler (`$t1BtnApply.Add_Click`)
is now a plain synchronous try/catch that sets `$window.Tag` and closes
directly — no factory-function continuation pattern needed at all for
that tab anymore. **This also fixed a latent bug while touching the
shared code**: `New-Tab2Continuation`'s final `$formRef.Tag` assignment
(both the winget-async branch and the synchronous fallthrough) hardcoded
`NeedsLogout = $false` even though the comment on `Show-LogoutPrompt`
already claimed item 7 could set it — in the actual pre-existing code, no
Tab 2 item ever threaded a real logout flag through. Adding item 4 (which
genuinely does need to signal logout) required adding real
`$needsLogoutArg` threading through that function, which now also means
`NeedsLogout` in Tab 2's result is no longer unconditionally false.

**Don't** reintroduce `Install-Language`/`Get-WindowsCapability` automation
for item 4, and don't move it back to a "Need Restart" tab — both were
deliberate, discussed decisions (see above), not oversights to "restore."

## Buddhist-year dates from Thai-format machines (2026-11-09, collector 5.2)

Real user report: an asset's antivirus showed "เหลือ 198308 วัน". Its expiry was stored as
2569-10-21, a Buddhist year read as the Gregorian year 2569, which is 543 years away. The
"SYNC ล่าสุด" column showed 2569 dates for the same reason.

**Cause.** The collector formatted dates with `ToString('yyyy-MM-dd')`, which follows the
Windows regional format. On a machine set to Thai that gives the Buddhist year. Reading a
date back with a plain date-only `[DateTime]::Parse('2026-10-21')` on such a machine gives
year 1483. (An ISO date *with* a time, like the session's `expires_at`, parses correctly,
so `Read-Session` was left alone.)

**Effect.** These machines never showed as having expired antivirus or a stale sync.

**Fixed in three places:**
- **Collector 5.2.** `$script:InvCulture` (InvariantCulture) is used for `LastSync`,
  `AVExpireDate`, the BIOS date, and reading `AVExpireDate` back (`ParseExact`). Tested
  with the thread culture set to th-TH: the old code gave 2569 and 1483, the new code gives
  2026 both ways.
- **Server.** `/exec` submit runs `AVExpireDate` and `LastSync` through
  `util.to_gregorian_year()` before parsing. Any year above 2400 has 543 subtracted, so
  older collector builds still in the field save correct dates. The string is fixed before
  parsing because a Buddhist 29 Feb (e.g. 2567-02-29) isn't a valid Gregorian date. Only
  the collector input is normalized; web forms are unchanged.
- **Existing rows.** Run `python -m app.fix_buddhist_dates` once after deploy.
  - With no flag it only lists the affected assets.
  - `--apply` saves the fix.
  - It touches only `assets.antivirus_expiry` and `assets.last_sync`, and only years above 2400.

**Tested** against a temp SQLite DB:
- A submit with Buddhist dates is stored as 2026; a Gregorian submit is unchanged.
- The fix script lists only the bad row, changes nothing without `--apply`, fixes both
  fields with it, leaves good rows alone, and finds nothing on a second run.
- **Not run** against the production database yet.

## Battery health (2026-11-25, collector 5.3)

`Get-BatteryHealth` (called from `Get-SystemInfo`) returns the battery health % as a string, ''
on desktops/failures; shown as a read-only row "สุขภาพแบตเตอรี่" and sent as `BatteryHealth`.
powercfg runs via `Start-Process -WindowStyle Hidden -Wait`, not `&`: the exe is built NoConsole,
so `&` on a console program flashes a black window (and its output would leak into the return
value). Read once per launch. Full design in `assets-employees.md` "Battery health".
