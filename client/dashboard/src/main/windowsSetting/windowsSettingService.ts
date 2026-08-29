import { shell } from 'electron'
import { execFile, spawn, type ChildProcessWithoutNullStreams } from 'child_process'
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

// Same command the old PowerShell dialog used for item 10 (see CLAUDE.md), just launched from
// Node instead of PowerShell's own Start-Process.
const SMART_CLEAN_COMMAND = "& ([scriptblock]::Create((irm 'https://debloat.raphi.re/')))"

function toErrorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err)
}

export class WindowsSettingService {
  private wingetProcess: ChildProcessWithoutNullStreams | null = null
  private onWingetOutput: ((chunk: string) => void) | null = null
  private onWingetDone: ((result: WingetDoneResult) => void) | null = null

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

  // detached + unref so the console survives independently of this app - it's not tied to this
  // app's own lifetime the way the winget job above is.
  runSmartClean(): Promise<WindowsSettingResult> {
    try {
      const child = spawn('powershell.exe', ['-NoExit', '-Command', SMART_CLEAN_COMMAND], {
        detached: true,
        stdio: 'ignore'
      })
      child.unref()
      return Promise.resolve({ ok: true })
    } catch (err) {
      return Promise.resolve({ ok: false, error: toErrorMessage(err) })
    }
  }
}
