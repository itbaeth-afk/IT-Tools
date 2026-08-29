import { app } from 'electron'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'fs'
import { join } from 'path'
import type { SetDisplayNameResult } from '@shared/api'

// The name shown in the title bar / tray tooltip / sidebar - a per-user cosmetic preference, not
// a shared contract with the Windows Service (unlike ProcessControlService/UsbControlService/
// systemMonitorRelay's %ProgramData%\ITAssetSync\... data directories), so it lives in the
// per-user userData folder instead. Deliberately editable at any time from Settings without a
// reinstall - unlike the technical product identity (exe filename, install folder, installer
// AppId), which is fixed at build time.
export const DEFAULT_DISPLAY_NAME = 'Touch Me If You Can'
const MAX_DISPLAY_NAME_LENGTH = 60

interface PersistedAppSettings {
  displayName: string
}

function appSettingsPath(): string {
  const dir = app.getPath('userData')
  if (!existsSync(dir)) mkdirSync(dir, { recursive: true })
  return join(dir, 'app-settings.json')
}

export class AppSettingsService {
  private path: string
  private displayName: string
  private displayNameListeners: Array<(name: string) => void> = []

  constructor() {
    this.path = appSettingsPath()
    this.displayName = this.load().displayName
  }

  private load(): PersistedAppSettings {
    if (!existsSync(this.path)) return { displayName: DEFAULT_DISPLAY_NAME }
    try {
      const json = JSON.parse(readFileSync(this.path, 'utf-8'))
      const name = typeof json.displayName === 'string' ? json.displayName.trim() : ''
      return { displayName: name || DEFAULT_DISPLAY_NAME }
    } catch {
      return { displayName: DEFAULT_DISPLAY_NAME }
    }
  }

  private persist(): void {
    writeFileSync(this.path, JSON.stringify({ displayName: this.displayName }), 'utf-8')
  }

  getDisplayName(): string {
    return this.displayName
  }

  setDisplayName(name: string): SetDisplayNameResult {
    const trimmed = name.trim()
    if (!trimmed) return { ok: false, error: 'empty' }
    if (trimmed.length > MAX_DISPLAY_NAME_LENGTH) return { ok: false, error: 'too_long' }
    this.displayName = trimmed
    this.persist()
    this.displayNameListeners.forEach((cb) => cb(this.displayName))
    return { ok: true, displayName: this.displayName }
  }

  onDisplayNameChanged(cb: (name: string) => void): () => void {
    this.displayNameListeners.push(cb)
    return () => {
      this.displayNameListeners = this.displayNameListeners.filter((l) => l !== cb)
    }
  }
}
