# Remote Support (RustDesk)

Added 2026-11-12. One-click remote control of any machine running Endpoint Smart Guard,
through our own self-hosted RustDesk server instead of AnyDesk or RustDesk's public servers.

## Why our own server

RustDesk's default install uses the free public servers, which are shared worldwide and
abroad. When a direct connection can't be made, the screen stream is relayed through them,
which is why sessions felt slow next to AnyDesk. With `hbbs` (ID/rendezvous) and `hbbr` (relay)
running on our own host, LAN sessions connect directly and remote ones relay through us.

## Where it runs (decided 2026-11-12)

The RustDesk server is its **own stack on 192.168.0.177** (the TrueNAS that also runs
WireGuard), not part of the IT-Tools stack on 192.168.10.3. IT-Tools never talks to it -- it only
stores the address/key/password and hands them to machines over the existing websocket (through
Cloudflare). Machines outside the office reach 192.168.0.177 through their existing WireGuard
config (`AllowedIPs = 192.168.0.0/24`, `PersistentKeepalive = 25` recommended), so **no router
port forward** for RustDesk. The Settings server address is the LAN IP `192.168.0.177`. Opening
TCP 21115-21117 / UDP 21116 to the internet was considered and rejected in favour of WireGuard.

## Pieces

| Where | What |
|---|---|
| `platform/rustdesk/docker-compose.yml` | `hbbs` + `hbbr` (`rustdesk/rustdesk-server:1.1.14`), `network_mode: host`, `-k _` (only clients with our key), key pair in `platform/rustdesk/data/` (gitignored, holds the private key). Deployed on 192.168.0.177, separate from `platform/docker-compose.yml` |
| `app/remote_support.py` | config get/save, signed `remote_config` frame, push to connected devices, `set_remote_id()`, `can_use()` |
| Settings → Endpoint → "Remote Support (RustDesk)" | server address, key (`id_ed25519.pub`), one shared permanent password (never echoed back; blank = keep). Saving pushes to every online device |
| `/remote-support` | cards: PC name, user, department, online/offline (live websocket registry), RustDesk ID. Click → `POST /remote-support/{id}/connect` → `rustdesk://<id>?password=...`. Every click is written to the asset's history (`AssetEventType.REMOTE_SUPPORT`) |
| `User.can_remote_support` | staff table column "Remote Support". Supervisor always on, Staff role never, Admin opt-in (default off). Added by `_ensure_columns()` at boot |
| `routers/endpoint.py` ws | sends the config frame on every connect; accepts `remote_info {rustdeskId}` |
| `/exec submit` | `RemoteID` key (not in FIELD_MAP): empty/invalid never clears a stored ID |
| `process-control-service/RemoteSupportWorker.cs` | applies the config with `rustdesk.exe --option ...` / `--password`, reads `--get-id` every 5 min, writes `%ProgramData%\ITAssetSync\RemoteSupport\status.json` |
| dashboard `main/remoteSupport/remoteSupport.ts` | forwards the frame to the service inbox, reads the ID from status.json; `AssetSyncClient.submit()` adds `RemoteID` to every submit; `EndpointBridge` reports it on connect and when it changes (local file check every 60 s, no network) |
| dashboard Windows Setting → "อัปเดต RustDesk" | `resources/rustdesk/Update-RustDesk.ps1` in an elevated console |
| `client/installer.iss` | bundles `RustDesk\rustdesk-<ver>-x86_64.exe` into `{app}\RustDesk`, silent-installs it only if RustDesk isn't already there |

## Security decisions

- **Only the service can change RustDesk** (RustDesk requires an elevated caller). The dashboard
  is a relay. The service inbox (`RemoteSupport\inbox`) is writable by every local user, so the
  frame is **RSA-signed with `SERVER_SIGNING_PRIVATE_KEY_B64`** (the existing
  server-authenticity key) and the service verifies it with the public key embedded in
  `RemoteSupportWorker.cs` (same values as `serverAuth.ts` / `config.json`; overridable in
  `appsettings.json` for tests only). Without this, any user could point RustDesk at their own
  server or set a password they know.
- **Replay protection**: the service never applies a `version` lower than the one it applied.
  A greater one is always applied; the same one only when rustdesk.exe changed since (see
  "Re-apply after a RustDesk update"). `version` = `max(old+1, unix seconds)`, so it keeps
  rising even after a DB restore.
- **Shared password** (explicit user choice 2026-11-12, over per-machine random passwords): a
  user who extracts it from their own machine could reach other machines. Rotate it from Settings
  if it leaks — every online device gets the new one immediately.
- The password is never rendered into `/remote-support` HTML; it only leaves the server in the
  connect response, one click at a time, and each click is logged.
- RustDesk is set to `verification-method=use-permanent-password` and `approve-mode=password`
  (IT gets in without the employee clicking accept — explicit user choice).
- No signing key configured (local dev) → the signature is empty → every device refuses.

## Process Control interaction

`hiddenTrustedFolders` gains `C:\Program Files\RustDesk` and `<install>\RustDesk` (setup/update
download folder), both admin-only. RustDesk's own files are filtered out of
`approvedComponents` in `persistRules()`, otherwise the update button would trigger a
"component-modified" block and cut remote support off right after updating.

## Update button

`Update-RustDesk.ps1` reads GitHub's latest release, compares with the installed
`ProductVersion`, downloads `rustdesk-<ver>-x86_64.exe` into `<install>\RustDesk`, checks the
GitHub-published SHA-256 `digest` and that the Authenticode signer is `O=PURSLANE` (RustDesk's
publisher), then runs `--silent-install` and waits up to 90 s for the new version. The ID survives, but
**server/key/password can be lost** (seen on a real machine 2026-12) — the service re-applies
them, see below. Console text is English (Windows PowerShell 5.1 console + Thai is unreliable).
Launched without `-NoExit` (2026-12-14, dashboard 2.0.15 / bundle 5.20, user request): on success
or "already up to date" the window closes itself after 3 s; on failure it waits for Enter so the
error can be read.
Dashboard 2.0.16 / bundle 5.21 (seen on a real machine): never `Start-Process -Wait` the installer —
in PS 5.1 it waits for all descendants, including the RustDesk tray app the installer leaves
running, so the window hung until the tray was quit. Use `-PassThru` + `WaitForExit(120 s)`, then
the version poll. Also an update over an existing install left RustDesk's own service stopped:
after the version check the script finds the service by `rustdesk.exe` path in `PathName`, waits
20 s for it, else sets it Automatic and starts it (failure → error, window stays open). The
installer-launched (elevated) RustDesk window is left alone — user chose no restart.

## Re-apply after a RustDesk update (2026-12-14, bundle 5.19)

Before 5.19 the service applied each config version once; after RustDesk lost its settings the
server's resend (every reconnect) was skipped as "already applied", so the host had to be set
again. Manual fix for older installs: press "บันทึกและส่งไปทุกเครื่อง" unchanged (new version) —
the `?` popover next to that button says so.

- `status.json` keeps `AppliedFingerprint` = rustdesk.exe ProductVersion|size|write time at the
  last successful apply.
- The verified signed request (raw `config` + `signature`) is kept in
  `RemoteSupport\applied\config-request.json`. Users can pre-create folders under ProgramData,
  so on every service start the folder's whole DACL is replaced (protected, SYSTEM +
  Administrators only — `icacls /grant:r` would keep a planted explicit entry), owner set to
  Administrators, a reparse point deleted, and every file inside deleted except the stored copy,
  which is recreated so it carries only the inherited ACL. The `.tmp` is deleted before each write. It holds the permanent password in plain text — accepted
  trade-off, admin-only. Re-verified (signature + `version == AppliedVersion`) every time it is
  loaded; a bad copy is deleted.
- Fingerprint differs → wait until it is unchanged for 45 s (installer keeps writing) → re-apply
  from the stored copy, retry every 2 min on failure. A resend of the same version also
  re-applies when the fingerprint differs, which fixes machines upgraded from <5.19 (no stored
  copy, empty fingerprint) once, on first dashboard connect.
- Not re-applied on every start or resend: setting the rendezvous server drops a live session.
- Why a fingerprint instead of reading `--option custom-rendezvous-server`: the read needs an
  elevated test we couldn't run, and if it printed nothing the service would re-apply forever.
- Tests: scratch console project compiling the real `RemoteSupportWorker.cs` with
  `RemoteSupport:DataDir` / `RustDeskExe` (a `.cmd` logging its args) / a throwaway RSA key
  (13 checks: pre-created folder with Everyone:F + planted files reset, once-only, older ignored,
  settle wait, re-apply once, upgrade path, tampered copy rejected, no password in status.json).
  Non-elevated, the test compiles a copy that also grants the test user (standing in for SYSTEM).

## Update prompt in the dashboard (2026-12-14, dashboard 2.0.14)

After unlock, `RustDeskUpdateBanner` (in `AppShell`) shows "มี RustDesk เวอร์ชันใหม่" with
"อัปเดตตอนนี้" (runs the same `Update-RustDesk.ps1` via UAC) and "ภายหลัง" (remembers that
version; a newer one is offered again). `rustDeskUpdateCheck.ts`: GitHub latest release at most
once a day per machine (60 req/h per IP, the office shares one IP), one attempt per app run on
failure, state in `userData\rustdesk-update-check.json`; offered only when RustDesk is installed,
installed ProductVersion (build suffix `+71` dropped) is lower, and the release has
`rustdesk-<v>-x86_64.exe`. Explicit user choice: prompt + click (UAC), not a silent service-side
update.

## Install / uninstall (global uninstaller rules)

- Existing RustDesk → left installed; the service just re-points it at our server (explicit
  user choice) and it is **not** marked as ours.
- Installed by us → `HKLM\Software\ITAssetSync\RustDeskInstalledByITAssetSync=1`.
- Uninstall deletes exactly `RemoteSupport\applied\config-request.json` (stored password) and
  that folder if empty; nothing else under ProgramData.
- Uninstall offers to remove RustDesk only when that flag is set, asks first (default **No**,
  also the silent-uninstall answer), runs `rustdesk.exe --uninstall`, logs it, then deletes the
  flag.

## Deploy checklist

1. IT-Tools host (192.168.10.3): `git pull` → `docker compose -f platform/docker-compose.yml up -d --build app`
2. 192.168.0.177: copy `platform/rustdesk/docker-compose.yml` there → `docker compose up -d`
   (or paste it as a TrueNAS custom app). Nothing else on that host is touched.
3. `cat data/id_ed25519.pub` → Settings → Endpoint: server `192.168.0.177`, key, password.
4. Office machines (including IT's) must reach 192.168.0.177 on TCP 21115-21117 / UDP 21116;
   outside machines via WireGuard.
5. IT machines also need RustDesk (the same installer works) so `rustdesk://` links open.
6. Turn on "Remote Support" per admin in the staff table.

## Tests (2026-11-12)

- Backend TestClient: permissions (403 / sidebar / supervisor-only toggle + settings), validation,
  live push + on-connect frame, signature over exact bytes, `remote_info`, invalid ID ignored,
  blank password kept, `/exec` RemoteID, cards, connect URL encoding, history log, verify-server
  unchanged after moving the signing helper.
- Service: harness + fake `rustdesk.exe` — command order/args (password with quotes/spaces
  intact), tampered/other-key/older-version/garbage requests rejected, password never logged.
- Not tested on a real RustDesk install yet (would install a service on the dev machine).

## Device grid: online first, grouped and sorted (2026-11-12)

`/remote-support` and `/endpoint-control` both use `web.device_groups_page()`: online group first,
then offline, each sorted by department, user name, PC name. Online status is the in-process
websocket registry, so it sorts in Python over the filtered set and paginates after.
`thai_sort_key()` files a leading vowel (เ แ โ ใ ไ) under the consonant after it; blank sorts
last. Online cards are tinted green with a solid pill, offline cards flat/muted (`.dev-card`,
`.dev-status` in app.css). Sidebar: both pages moved into a "Support" group (Endpoint Control
still supervisor-only).

"Online" means Endpoint Smart Guard's websocket (through Cloudflare) is up -- not that RustDesk
is registered. A machine outside the office with WireGuard off shows online but RustDesk says
"ID does not exist" (seen 2026-11-12).

## New-server guide button (2026-11-13)

The RustDesk card in Settings → Endpoint has an icon-only button (`bi-journal-code`, `.icon-btn`,
44px, label in `aria-label`/`title`) in its header that opens `#rustdeskServerGuide`: a step-by-step
guide for standing up hbbs/hbbr on a new host (compose file, keeping the old key by copying `data/`,
ports, reading the public key, saving it here, WireGuard AllowedIPs, testing, "Not ready" checks).
Icon-only because the user asked for a button that doesn't clutter the card.

- No IPs are hardcoded in the guide: the server address differs per site.
- The guide names `data/id_ed25519.pub`, unlike the Key popover (which the user asked not to point
  at the file): the guide is an explicit setup procedure behind a click on a supervisor-only tab.
- Each command block has its own copy button; "คัดลอกทั้งหมด" rebuilds plain text with step numbers
  (`innerText` drops `<ol>` numbering). Clipboard API needs a secure context, so LAN `http://` falls
  back to a hidden textarea + `execCommand('copy')`.
- Keep the compose text in the modal in sync with `platform/rustdesk/docker-compose.yml`.

The Settings key-status badge for RustDesk was removed the same day; see `web-ui.md`.
