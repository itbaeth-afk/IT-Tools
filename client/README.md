# IT Asset Sync — Client

A Windows-only PowerShell tool that does two things in one window:

1. **Collect & submit** the PC's hardware/OS info (plus user-entered fields
   like department, AV, AV expiry) to the platform's `/exec` endpoint.
2. **Windows Config** (new) — read the current state and optionally change:
   - Computer name (requires Admin + reboot)
   - Delivery Optimization "Allow downloads from other devices" (Admin)
   - Language for non-Unicode programs / System Locale (Admin + reboot)
   - Windows Display Language (add Thai / set Thai / set English)
   - Switch Input Language hotkey (per-user, no Admin)
   - Time Zone + optional NTP resync via `w32tm /resync` (Admin)

The Windows Config dialog uses a **tick-then-Apply** model: tick the items
to change, pick the value for each, press **ตกลง (Apply)**. If any applied
change needs a reboot, a popup appears asking whether to restart now. The
popup auto-closes after 10 seconds (treated as "no") and "ตกลง" schedules
`shutdown /r /t 10` so Windows can show its own grace-period toast.

## Files

| File | Purpose |
|---|---|
| `ITAssetSync.ps1` | The whole app (GUI + collector + system settings) |
| `config.json` | Build-time config. Edit `webAppUrl`, `token`, `defaultEmailDomain` here before running `build.ps1`; the values are baked into the resulting `.exe` so distributed copies have nothing to configure. |
| `build.ps1` | Inlines `config.json` + `server/AppsScript.gs` + the PS code, then runs PS2EXE to produce a single `.exe` |
| `launch.cmd` | AV-friendly launcher (no PS2EXE wrapper). Recommended for environments where Defender / corporate AV flags the .exe. |
| `launch-admin.cmd` | Same as `launch.cmd` but triggers a UAC prompt — use this when you need the Admin-only actions in Windows Config. |
| `test-collect.ps1` | Headless dump of what `Get-SystemInfo` detects + optional `-Submit` against an `/exec` URL |
| `test-syssettings.ps1` | Headless dump of the Windows Config current state (read-only) |

## Running

**Easiest (no Admin needed for asset collection):**
```cmd
launch.cmd
```

**With Admin (for Windows Config actions on HKLM):**
```cmd
launch-admin.cmd
```

**Or build the single .exe** (kept for backward compatibility):
```powershell
.\build.ps1
.\ITAssetSync.exe
```

## Antivirus considerations

PS2EXE-wrapped `.exe` files are a well-known false-positive trigger for many
AV engines (Defender included, occasionally). If your environment flags the
build, in order of preference:

1. **Ship the `.cmd` + `.ps1` instead of `.exe`.** `powershell.exe` is
   Microsoft-signed; loading a plain-text `.ps1` is the lowest-friction path.
   Both launcher scripts in this folder do exactly that.

2. **Code-sign `ITAssetSync.ps1` with a self-signed certificate and deploy
   the cert to Trusted Publishers via GPO.** Then set the execution policy
   to `AllSigned` or `RemoteSigned` so signed scripts run silently.
   ```powershell
   $cert = New-SelfSignedCertificate -Subject "CN=IT Asset Sync Signing" `
       -CertStoreLocation Cert:\CurrentUser\My -Type CodeSigningCert
   Set-AuthenticodeSignature -FilePath .\ITAssetSync.ps1 -Certificate $cert
   ```
   Export the cert public key (`.cer`) and push it to
   `Computer Configuration → Policies → Windows Settings → Security Settings
   → Public Key Policies → Trusted Publishers` via Group Policy.

3. **Add a Defender exclusion** for the deployed path (`\\server\IT$\` or
   wherever) via GPO / Intune. Same model works for SCCM-deployed binaries.

4. **Last resort: submit the build hash** to Microsoft Defender's
   false-positive intake so the specific build is whitelisted. This needs
   re-submission whenever `build.ps1` produces a new hash.

The `.ps1` source itself uses no encoded commands, `Invoke-Expression`, or
dynamic DLL loads — just stock Microsoft cmdlets (`Get-CimInstance`,
`Set-WinSystemLocale`, `Set-DOConfig`, …) so it sits well under the usual
heuristic thresholds.

## Permissions matrix

| Action | Admin? | Reboot? |
|---|---|---|
| Submit asset / `Get-SystemInfo` | ✗ | ✗ |
| Rename Computer | ✔ | ✔ |
| Delivery Optimization mode | ✔ | ✗ |
| System Locale (non-Unicode) | ✔ | ✔ |
| Add Thai + install language pack | ✔ | sign-out |
| Set Windows display language | ✗ | sign-out |
| Switch Input hotkey | ✗ | sign-out |
| Set Time Zone | ✔ | ✗ |
| NTP resync (`w32tm /resync`) | ✔ | ✗ |
