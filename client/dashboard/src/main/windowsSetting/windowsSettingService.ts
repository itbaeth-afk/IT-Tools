import { shell } from 'electron'
import { execFile, spawn, type ChildProcessWithoutNullStreams } from 'child_process'
import { existsSync } from 'fs'
import { join } from 'path'
import type { WindowsSettingDeepLink, WindowsSettingResult, WingetDoneResult } from '@shared/windowsSetting'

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
  rename: 'ms-settings:about',
  'delivery-optimization': 'ms-settings:delivery-optimization',
  'display-language': 'ms-settings:regionlanguage',
  // ms-settings:typing-advanced (the original Phase 2 design pick) was tested for real on a
  // second machine and confirmed to fall back to the Settings Home page -- not a valid page ID
  // on that Windows build. ms-settings:typing (the general Typing page, which has an "Advanced
  // keyboard settings" link at the bottom -- one extra click, same shape as the System Locale
  // item's own "opens Region, admin clicks through" design) was confirmed working there instead.
  // The classic rundll32 shell32.dll,Control_RunDLL input.dll route was ruled out earlier still
  // (confirmed broken -- process launches, no window ever appears -- on a different machine).
  'input-hotkey': 'ms-settings:typing',
  'time-zone': 'ms-settings:dateandtime'
}

const WINGET_UPGRADE_ARGS = [
  'upgrade',
  '--all',
  // Without this, winget silently skips any package whose installed version it can't determine,
  // undercutting "update everything supported" -- see CLAUDE.md's Windows Config item 8 history.
  '--include-unknown',
  '--silent',
  '--accept-package-agreements',
  '--accept-source-agreements'
]

function toErrorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err)
}

export class WindowsSettingService {
  private wingetProcess: ChildProcessWithoutNullStreams | null = null
  private onWingetOutput: ((chunk: string) => void) | null = null
  private onWingetDone: ((result: WingetDoneResult) => void) | null = null

  // Path to the bundled Win11Debloat.ps1 (resources/win11debloat/Win11Debloat.ps1, see
  // electron-builder.yml's extraResources), resolved once in main/index.ts (dev vs. packaged
  // path differ) and passed in here rather than each service re-deriving it.
  constructor(private readonly smartCleanScriptPath: string) {}

  setWingetListeners(onOutput: (chunk: string) => void, onDone: (result: WingetDoneResult) => void): void {
    this.onWingetOutput = onOutput
    this.onWingetDone = onDone
  }

  async openDeepLink(target: WindowsSettingDeepLink): Promise<WindowsSettingResult> {
    try {
      await shell.openExternal(DEEP_LINK_URIS[target])
      return { ok: true }
    } catch (err) {
      return { ok: false, error: toErrorMessage(err) }
    }
  }

  // intl.cpl / netplwiz.exe aren't ms-settings: URIs, so shell.openExternal() doesn't apply --
  // launch them directly, same as any other Windows executable already on PATH.
  openSystemLocale(): Promise<WindowsSettingResult> {
    return this.launchDetached('control.exe', ['intl.cpl'])
  }

  openLocalAccountPassword(): Promise<WindowsSettingResult> {
    return this.launchDetached('netplwiz.exe', [])
  }

  private launchDetached(command: string, args: string[]): Promise<WindowsSettingResult> {
    return new Promise((resolve) => {
      execFile(command, args, (error) => {
        resolve(error ? { ok: false, error: error.message } : { ok: true })
      })
    })
  }

  isWingetAvailable(): Promise<boolean> {
    return new Promise((resolve) => {
      execFile('winget', ['--version'], (error) => resolve(!error))
    })
  }

  async runWingetUpgrade(): Promise<WindowsSettingResult> {
    if (this.wingetProcess) return { ok: false, error: 'already_running' }
    try {
      const child = spawn('winget', WINGET_UPGRADE_ARGS)
      this.wingetProcess = child
      child.stdout.on('data', (chunk: Buffer) => this.onWingetOutput?.(chunk.toString()))
      child.stderr.on('data', (chunk: Buffer) => this.onWingetOutput?.(chunk.toString()))
      child.on('error', (err) => {
        this.wingetProcess = null
        this.onWingetOutput?.(toErrorMessage(err))
        this.onWingetDone?.({ code: null })
      })
      child.on('close', (code) => {
        this.wingetProcess = null
        this.onWingetDone?.({ code })
      })
      return { ok: true }
    } catch (err) {
      this.wingetProcess = null
      return { ok: false, error: toErrorMessage(err) }
    }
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
    try {
      const psSingleQuote = (s: string): string => `'${s.replace(/'/g, "''")}'`
      const elevatedArgs = ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', this.smartCleanScriptPath]
        .map(psSingleQuote)
        .join(',')
      const elevateCommand = `Start-Process ${psSingleQuote(WINDOWS_POWERSHELL_EXE)} -Verb RunAs -ArgumentList ${elevatedArgs}`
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
