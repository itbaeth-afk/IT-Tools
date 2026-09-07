import { shell } from 'electron'
import { execFile, spawn, type ChildProcessWithoutNullStreams } from 'child_process'
import { existsSync } from 'fs'
import type { WindowsSettingDeepLink, WindowsSettingResult, WingetDoneResult } from '@shared/windowsSetting'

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
  // detached + unref so the console/GUI survives independently of this app's own lifetime, same
  // as the original design.
  runSmartClean(): Promise<WindowsSettingResult> {
    if (!existsSync(this.smartCleanScriptPath)) {
      return Promise.resolve({ ok: false, error: 'script_missing' })
    }
    try {
      const child = spawn(
        'powershell.exe',
        ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', this.smartCleanScriptPath],
        { detached: true, stdio: 'ignore' }
      )
      // Without this, a spawn failure that only surfaces asynchronously (e.g. powershell.exe not
      // resolvable on PATH in some locked-down environment) would emit an unhandled 'error' event
      // and crash this whole process outright -- Node's default behavior for an EventEmitter with
      // no 'error' listener. Fires after the promise below has already resolved either way, since
      // this is deliberately fire-and-forget (see the class-level comment on the old version) --
      // there's nothing left to report it to, so just make sure it can't take the app down.
      child.on('error', () => {})
      child.unref()
      return Promise.resolve({ ok: true })
    } catch (err) {
      return Promise.resolve({ ok: false, error: toErrorMessage(err) })
    }
  }
}
