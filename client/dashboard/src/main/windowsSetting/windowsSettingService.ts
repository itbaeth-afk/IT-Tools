import { shell } from 'electron'
import { execFile, spawn } from 'child_process'
import { existsSync } from 'fs'
import { join } from 'path'
import type { WindowsSettingDeepLink, WindowsSettingResult } from '@shared/windowsSetting'

// Win11Debloat.ps1 explicitly refuses to run under PowerShell 7/Core (its own
// `$PSVersionTable.PSEdition -eq 'Core'` guard prints an error and `exit 1` immediately -- see
// runSmartClean()'s own comment) since it depends on Windows-PowerShell-5.1-only modules (Appx,
// Get-ComputerRestorePoint). A real user report ("the console flashes open and disappears, no
// program") on a machine that also has PowerShell 7 installed matches this exactly: `Start-Process
// powershell` resolves the bare name via PATH/App Paths, which is normally Windows PowerShell --
// but relying on that resolution at all is one more thing that can differ machine to machine for
// no reason, when the real requirement is "always the genuine v1.0 Windows PowerShell, never
// whatever `powershell` happens to mean on this specific machine." Both the outer elevation shim
// and the elevated target it launches are pinned to this exact path instead of the bare name.
const WINDOWS_POWERSHELL_EXE = join(
  process.env.SystemRoot || process.env.WINDIR || 'C:\\Windows',
  'System32',
  'WindowsPowerShell',
  'v1.0',
  'powershell.exe'
)

const DEEP_LINK_URIS: Record<WindowsSettingDeepLink, string> = {
  'delivery-optimization': 'ms-settings:delivery-optimization',
  'display-language': 'ms-settings:regionlanguage'
}

// control.exe input.dll,,{GUID}{HOTKEYS} opens the classic "Text Services and Input Languages"
// dialog straight to its Advanced Key Settings tab -- confirmed on a real machine via an
// EnumWindows before/after check (a genuinely new window appears), unlike the rundll32-based
// classic route (rundll32.exe shell32.dll,Control_RunDLL input.dll,,{GUID}{HOTKEYS} -- no window
// ever appears) or ms-settings:typing (opens the general Typing page, one extra click away).
const INPUT_HOTKEYS_CPL_ARG = 'input.dll,,{C07337D3-DB2C-4D0B-9A93-B722A6C106E2}{HOTKEYS}'

// --include-unknown: without it winget silently skips any package whose installed version it
// can't determine, undercutting "update everything supported".
const WINGET_UPGRADE_COMMAND =
  'winget upgrade --all --include-unknown --silent --accept-package-agreements --accept-source-agreements'

function toErrorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err)
}

export class WindowsSettingService {
  // Path to the bundled Win11Debloat.ps1 (resources/win11debloat/Win11Debloat.ps1, see
  // electron-builder.yml's extraResources), resolved once in main/index.ts (dev vs. packaged
  // path differ) and passed in here rather than each service re-deriving it.
  constructor(
    private readonly smartCleanScriptPath: string,
    private readonly rustDeskUpdateScriptPath: string,
    private readonly rustDeskSetupDir: string
  ) {}


  async openDeepLink(target: WindowsSettingDeepLink): Promise<WindowsSettingResult> {
    try {
      await shell.openExternal(DEEP_LINK_URIS[target])
      return { ok: true }
    } catch (err) {
      return { ok: false, error: toErrorMessage(err) }
    }
  }

  // intl.cpl / netplwiz.exe / SystemPropertiesComputerName.exe / timedate.cpl aren't ms-settings:
  // URIs, so shell.openExternal() doesn't apply -- launch them via launchViaShellExecute() instead
  // of a plain spawn()/execFile() call, see that method's own comment for why.
  openSystemLocale(): Promise<WindowsSettingResult> {
    return this.launchViaShellExecute('control.exe', 'intl.cpl')
  }

  openLocalAccountPassword(): Promise<WindowsSettingResult> {
    return this.launchViaShellExecute('netplwiz.exe')
  }

  // See INPUT_HOTKEYS_CPL_ARG's own comment -- opens straight to the Advanced Key Settings tab,
  // not the general Typing page a deep link would land on.
  openInputHotkeys(): Promise<WindowsSettingResult> {
    return this.launchViaShellExecute('control.exe', INPUT_HOTKEYS_CPL_ARG)
  }

  // SystemPropertiesComputerName.exe opens System Properties straight to the Computer Name tab
  // (its "Change..." button is right there) -- confirmed on a real machine via an EnumWindows
  // before/after check; no argument needed, unlike ms-settings:about's general About page.
  openRenamePc(): Promise<WindowsSettingResult> {
    return this.launchViaShellExecute('SystemPropertiesComputerName.exe')
  }

  // control.exe timedate.cpl opens the classic Date and Time dialog, which has "Change time
  // zone..." right on its first tab -- confirmed the same way, unlike ms-settings:dateandtime's
  // general Date & time page.
  openTimeZone(): Promise<WindowsSettingResult> {
    return this.launchViaShellExecute('control.exe', 'timedate.cpl')
  }

  // Launches via a hidden `Start-Process` PowerShell shim (ShellExecute semantics), NOT a direct
  // spawn()/execFile() call (plain CreateProcess) -- confirmed by direct testing on a real machine
  // that this is a real correctness requirement, not a style choice. `SystemPropertiesComputerName
  // .exe` and `netplwiz.exe` both carry a manifest that requires administrator privileges merely
  // to START, not just to make a change -- confirmed via .NET's Process.Start(UseShellExecute:
  // $false) (the same CreateProcess path spawn()/execFile() use) against both, which threw the
  // real Win32 error **740, ERROR_ELEVATION_REQUIRED** (Node reports this as a vague "spawn ...
  // EACCES", not as elevation-specific). CreateProcess has no way to honor that manifest at all --
  // only ShellExecute (what double-clicking in Explorer, PowerShell's `Start-Process`, and
  // Electron's own `shell.openExternal()`/`shell.openPath()` all use for local targets) does,
  // which is what actually shows the real UAC consent prompt (or silently auto-approves it, on a
  // machine whose UAC policy is configured that way, confirmed on this dev box) instead of just
  // failing outright with no window and no visible reason. Applied uniformly to every item on
  // this tab -- including the control.exe targets that don't need elevation at all and already
  // worked fine via plain CreateProcess -- so a future admin-only applet added here can never
  // silently reintroduce this exact failure.
  //
  // No `detached: true` on this shim -- same hard-won lesson as runSmartClean()'s own shim just
  // above it in this file (confirmed there by direct, repeated testing): `detached: true` on a
  // shim whose only job is calling `Start-Process` and returning can silently break that nested
  // call, with no error and no visible symptom beyond "nothing happened." The shim is naturally
  // short-lived (it only ever runs `Start-Process` and exits) and doesn't need to survive this
  // app's own lifetime independently -- whatever it launches (elevated or not) is already its own
  // separate process tree the instant `Start-Process` hands it off, regardless of the shim's own
  // `detached` state.
  //
  // This still only ever reports whether the *shim itself* spawned, not whether the real target
  // actually opened or whether a UAC prompt was accepted -- the same accepted "fire-and-forget"
  // limitation runSmartClean() already has, for the same reason (there is no synchronous result to
  // wait for or report back from a detached GUI tool's own eventual outcome).
  private launchViaShellExecute(filePath: string, arg?: string): Promise<WindowsSettingResult> {
    return new Promise((resolve) => {
      try {
        const psSingleQuote = (s: string): string => `'${s.replace(/'/g, "''")}'`
        const argList = arg !== undefined ? ` -ArgumentList ${psSingleQuote(arg)}` : ''
        const command = `Start-Process -FilePath ${psSingleQuote(filePath)}${argList}`
        const child = spawn(
          WINDOWS_POWERSHELL_EXE,
          ['-NoProfile', '-WindowStyle', 'Hidden', '-Command', command],
          { stdio: 'ignore', windowsHide: true }
        )
        let settled = false
        child.once('spawn', () => {
          if (settled) return
          settled = true
          resolve({ ok: true })
        })
        child.once('error', (err) => {
          if (settled) return
          settled = true
          resolve({ ok: false, error: toErrorMessage(err) })
        })
      } catch (err) {
        resolve({ ok: false, error: toErrorMessage(err) })
      }
    })
  }

  isWingetAvailable(): Promise<boolean> {
    return new Promise((resolve) => {
      execFile('winget', ['--version'], (error) => resolve(!error))
    })
  }

  // Runs elevated in its own console, like every other admin action on this tab. Unelevated,
  // winget could not update machine-wide (Program Files) packages. -NoExit leaves the per-package
  // result on screen for the admin to read.
  runWingetUpgrade(): Promise<WindowsSettingResult> {
    return this.launchElevatedPowerShell(`-NoProfile -NoExit -Command "${WINGET_UPGRADE_COMMAND}"`)
  }

  // Runs the bundled Win11Debloat.ps1 directly from disk -- NOT `irm https://debloat.raphi.re/ |
  // iex` (the original design, see CLAUDE.md history for this item). That "download and execute
  // a remote script" pattern is exactly what Windows Defender/EDR/AMSI commonly kill on sight
  // (a real reported bug: clicking Run visibly did nothing, no window, no error -- the process
  // was almost certainly being terminated before it could draw anything), and it also silently
  // depends on outbound HTTPS to debloat.raphi.re/github.com being reachable at click time. A
  // local .ps1 run via -File has neither problem, and lets the org pin a specific vetted version
  // instead of always trusting whatever's live on the upstream shortlink at that moment (a
  // tradeoff explicitly accepted: updating the bundled copy is now this app's own job, not
  // automatic). -File (not -Command) is used so the script's own `param()` block and its relative
  // references to Config/Regfiles/Scripts/Schemas/Assets resolve correctly -- those only work
  // when PowerShell knows the file's real path ($PSScriptRoot), which -Command input never sets.
  //
  // Requests elevation explicitly via `Start-Process -Verb RunAs`, unlike the old PowerShell
  // collector's Windows Config dialog (see CLAUDE.md's "Things to NOT do" history for this item),
  // which deliberately skipped -Verb RunAs on the theory that this button was only ever enabled
  // once the WHOLE dialog was already running elevated -- so the spawned child already inherited
  // that elevation. That precondition doesn't exist in this Electron dashboard: this "Windows
  // Setting" tab has no elevation gate anywhere (by design -- see the top-of-file comment), so
  // this app itself is normally NOT elevated, and a spawned child can never be more elevated than
  // its own parent. Without asking for elevation here, Win11Debloat.ps1's OWN internal admin check
  // still runs (it's not modified) and falls into ITS interactive `Read-Host "Restart as
  // Administrator? (y/n)"` prompt -- confirmed by a real user report ("clicked Run, nothing
  // happened") and reproduced directly: the console does open and DOES print the prompt, but it's
  // easy to miss entirely, and answering it is a second manual step the confirm dialog never
  // mentioned. Requesting elevation from here instead means the very first thing the user sees
  // after clicking is a normal Windows UAC consent prompt -- declining it is a normal, silent no-op
  // (same as declining UAC anywhere else), and accepting it launches the real script in its own
  // new elevated console, same as before. A hidden intermediary `powershell.exe` (`-WindowStyle
  // Hidden`) is what actually issues the `Start-Process -Verb RunAs` call -- Node's `spawn()` has
  // no native equivalent to the Win32 "runas" ShellExecute verb, only `Start-Process`'s own
  // `-Verb RunAs` does, so a one-line PowerShell shim is the standard way to request it from a
  // non-shell process.
  //
  // The shim is spawned WITHOUT `detached: true` -- confirmed by direct, repeated, isolated
  // testing (5 variants toggling detached/windowsHide independently) that `detached: true` on
  // THIS specific shim silently breaks its own nested `Start-Process -Verb RunAs` call: the outer
  // shim still exits cleanly (code 0, no thrown error), but the elevated grandchild it's supposed
  // to launch simply never appears -- no UAC prompt, no console, nothing, on a real machine with
  // a real interactive desktop. `windowsHide` made no difference either way; `detached` alone was
  // the one variable that mattered every time. This matches a real user report of exactly this
  // symptom ("clicked Run, nothing happened -- not even a UAC prompt"). The shim itself is
  // short-lived by design (it only ever runs `Start-Process` and returns), so it doesn't need
  // `detached` to survive independently -- only the REAL elevated process launched via
  // `-Verb RunAs` needs to (and does: a `Start-Process`-elevated process is its own new process
  // tree entirely, outside of Node's, regardless of whether the shim that requested it was
  // detached from this app).
  runSmartClean(): Promise<WindowsSettingResult> {
    if (!existsSync(this.smartCleanScriptPath)) {
      return Promise.resolve({ ok: false, error: 'script_missing' })
    }
    // One pre-quoted string, never an array: Windows PowerShell's Start-Process joins an
    // -ArgumentList array with plain spaces and does NOT quote elements, so the installed path
    // (C:\Program Files\...) got split at the space and `-File` pointed at a nonexistent
    // "C:\Program" -- the elevated console printed an error and closed instantly (real user
    // report; reproduced with a spaced test path: array form never ran, quoted string did).
    // -NoExit keeps the console open if the script ever fails, so the error stays readable.
    return this.launchElevatedPowerShell(
      `-NoProfile -ExecutionPolicy Bypass -NoExit -File "${this.smartCleanScriptPath}"`
    )
  }

  // Matches by exact package name only (--exact), so nothing that merely looks similar is ever
  // removed. -NoExit leaves winget's own result on screen for the admin to read.
  removeWebExperiencePack(): Promise<WindowsSettingResult> {
    return this.launchElevatedPowerShell(
      `-NoProfile -NoExit -Command "winget uninstall --name 'Windows Web Experience Pack' --exact --accept-source-agreements"`
    )
  }

  // The script checks GitHub's latest release, downloads into rustDeskSetupDir (Program Files,
  // trusted by Process Control), verifies the publisher signature + published SHA-256, then runs
  // RustDesk's own --silent-install. Same quoted single-string -ArgumentList as runSmartClean().
  // No -NoExit: the script closes its own window on success and waits for Enter on failure.
  updateRustDesk(): Promise<WindowsSettingResult> {
    if (!existsSync(this.rustDeskUpdateScriptPath)) {
      return Promise.resolve({ ok: false, error: 'script_missing' })
    }
    return this.launchElevatedPowerShell(
      `-NoProfile -ExecutionPolicy Bypass -File "${this.rustDeskUpdateScriptPath}" -SetupDir "${this.rustDeskSetupDir}"`
    )
  }

  private launchElevatedPowerShell(elevatedArgs: string): Promise<WindowsSettingResult> {
    try {
      const psSingleQuote = (s: string): string => `'${s.replace(/'/g, "''")}'`
      const elevateCommand = `Start-Process ${psSingleQuote(WINDOWS_POWERSHELL_EXE)} -Verb RunAs -ArgumentList ${psSingleQuote(elevatedArgs)}`
      const child = spawn(
        WINDOWS_POWERSHELL_EXE,
        ['-NoProfile', '-WindowStyle', 'Hidden', '-Command', elevateCommand],
        { stdio: 'ignore', windowsHide: true }
      )
      // Without this, a spawn failure that only surfaces asynchronously (e.g. powershell.exe not
      // resolvable on PATH in some locked-down environment) would emit an unhandled 'error' event
      // and crash this whole process outright -- Node's default behavior for an EventEmitter with
      // no 'error' listener. Fires after the promise below has already resolved either way, since
      // this is deliberately fire-and-forget (see the class-level comment on the old version) --
      // there's nothing left to report it to, so just make sure it can't take the app down.
      child.on('error', () => {})
      return Promise.resolve({ ok: true })
    } catch (err) {
      return Promise.resolve({ ok: false, error: toErrorMessage(err) })
    }
  }
}
