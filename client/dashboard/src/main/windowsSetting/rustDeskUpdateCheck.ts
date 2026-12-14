import { execFile } from 'child_process'
import { existsSync, readFileSync, writeFileSync } from 'fs'
import { join } from 'path'
import type { RustDeskUpdateInfo } from '@shared/windowsSetting'

const RELEASE_URL = 'https://api.github.com/repos/rustdesk/rustdesk/releases/latest'
// GitHub allows 60 unauthenticated API calls per hour per IP, and a whole office shares one IP,
// so each machine asks at most once a day (and at most once per app run when that fails).
const CHECK_INTERVAL_MS = 24 * 60 * 60 * 1000
const REQUEST_TIMEOUT_MS = 10_000

interface CheckState {
  checkedAt: number
  latest: string
  dismissed: string
}

function parseVersion(text: string): number[] | null {
  // ProductVersion looks like "1.5.3+71"; tags like "1.4.2".
  const core = text.trim().replace(/^v/, '').replace(/[^0-9.].*$/, '')
  if (!/^\d+(\.\d+)*$/.test(core)) return null
  return core.split('.').map(Number)
}

function isNewer(latest: number[], installed: number[]): boolean {
  for (let i = 0; i < Math.max(latest.length, installed.length); i++) {
    const a = latest[i] ?? 0
    const b = installed[i] ?? 0
    if (a !== b) return a > b
  }
  return false
}

export class RustDeskUpdateCheck {
  private readonly rustDeskExe: string
  private triedThisRun = false
  private inFlight: Promise<RustDeskUpdateInfo | null> | null = null

  constructor(private readonly statePath: string) {
    this.rustDeskExe = join(process.env.ProgramFiles || 'C:\\Program Files', 'RustDesk', 'rustdesk.exe')
  }

  /** null when there is nothing to offer: RustDesk not installed, already current, the release
   * has no Windows installer yet (Update-RustDesk.ps1 needs it), the admin chose "later" for this
   * version, or the check failed. */
  check(): Promise<RustDeskUpdateInfo | null> {
    this.inFlight ??= this.runCheck().finally(() => {
      this.inFlight = null
    })
    return this.inFlight
  }

  private async runCheck(): Promise<RustDeskUpdateInfo | null> {
    if (!existsSync(this.rustDeskExe)) return null
    const state = this.loadState()
    if (Date.now() - state.checkedAt > CHECK_INTERVAL_MS && !this.triedThisRun) {
      this.triedThisRun = true
      const latest = await this.fetchLatest()
      if (latest !== null) {
        state.checkedAt = Date.now()
        state.latest = latest
        this.saveState(state)
      }
    }
    if (!state.latest || state.latest === state.dismissed) return null
    const installed = await this.installedVersion()
    const latestParts = parseVersion(state.latest)
    const installedParts = installed ? parseVersion(installed) : null
    if (!latestParts || !installedParts || !isNewer(latestParts, installedParts)) return null
    return { installed: installedParts.join('.'), latest: state.latest }
  }

  dismiss(latest: string): void {
    const state = this.loadState()
    state.dismissed = latest
    this.saveState(state)
  }

  /** '' when the latest release has no x86_64 installer; null when the check failed. */
  private async fetchLatest(): Promise<string | null> {
    try {
      const response = await fetch(RELEASE_URL, {
        headers: { 'User-Agent': 'Endpoint-Smart-Guard', Accept: 'application/vnd.github+json' },
        signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS)
      })
      if (!response.ok) return null
      const release = (await response.json()) as { tag_name?: string; assets?: { name?: string }[] }
      const version = String(release.tag_name ?? '').replace(/^v/, '')
      if (!parseVersion(version)) return null
      const assetName = `rustdesk-${version}-x86_64.exe`
      return release.assets?.some((asset) => asset.name === assetName) ? version : ''
    } catch {
      return null
    }
  }

  private installedVersion(): Promise<string | null> {
    // Electron has no file-version API; same Windows PowerShell read Update-RustDesk.ps1 does.
    const script = `$i=(Get-Item -LiteralPath $env:RUSTDESK_EXE).VersionInfo; if($i.ProductVersion){$i.ProductVersion}else{$i.FileVersion}`
    return new Promise((resolve) => {
      execFile(
        join(process.env.SystemRoot || 'C:\\Windows', 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe'),
        ['-NoProfile', '-NonInteractive', '-Command', script],
        { windowsHide: true, timeout: 15_000, env: { ...process.env, RUSTDESK_EXE: this.rustDeskExe } },
        (error, stdout) => resolve(error ? null : stdout.trim() || null)
      )
    })
  }

  private loadState(): CheckState {
    try {
      const raw = JSON.parse(readFileSync(this.statePath, 'utf8')) as Partial<CheckState>
      return {
        checkedAt: Number(raw.checkedAt) || 0,
        latest: String(raw.latest ?? ''),
        dismissed: String(raw.dismissed ?? '')
      }
    } catch {
      return { checkedAt: 0, latest: '', dismissed: '' }
    }
  }

  private saveState(state: CheckState): void {
    try {
      writeFileSync(this.statePath, JSON.stringify(state))
    } catch {
      // Only costs an extra check next time.
    }
  }
}
