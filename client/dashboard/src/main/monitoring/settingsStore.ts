import { app, safeStorage } from 'electron'
import { existsSync, readFileSync, writeFileSync } from 'fs'
import { join } from 'path'
import { DEFAULT_RETENTION_SETTINGS, type RetentionSettings } from '@shared/monitoring'

const SETTINGS_FILE = 'monitoring-settings.bin'

export class MonitoringSettingsStore {
  private filePath: string
  private settings: RetentionSettings

  constructor() {
    this.filePath = join(app.getPath('userData'), SETTINGS_FILE)
    this.settings = this.load()
  }

  private load(): RetentionSettings {
    if (!existsSync(this.filePath)) return { ...DEFAULT_RETENTION_SETTINGS }
    try {
      const raw = readFileSync(this.filePath)
      const json =
        safeStorage.isEncryptionAvailable() && raw.length > 0
          ? safeStorage.decryptString(raw)
          : raw.toString('utf-8')
      return { ...DEFAULT_RETENTION_SETTINGS, ...JSON.parse(json) }
    } catch {
      return { ...DEFAULT_RETENTION_SETTINGS }
    }
  }

  private persist(): void {
    const json = JSON.stringify(this.settings)
    const buffer = safeStorage.isEncryptionAvailable()
      ? safeStorage.encryptString(json)
      : Buffer.from(json, 'utf-8')
    writeFileSync(this.filePath, buffer)
  }

  get(): RetentionSettings {
    return this.settings
  }

  set(settings: RetentionSettings): void {
    this.settings = settings
    this.persist()
  }
}
