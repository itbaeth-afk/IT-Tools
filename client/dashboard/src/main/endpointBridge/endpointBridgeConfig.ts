import { app } from 'electron'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'fs'
import { join } from 'path'

// Where this specific dashboard install should report to, and the shared static secret it
// authenticates with -- see CLAUDE.md "Endpoint Control" Phase 3, redesigned. Unlike the
// PowerShell collector's client/config.json (baked in at build time, one build per org), this
// dashboard has no per-org build pipeline yet, so the same "runtime-configured JSON file under
// userData" pattern as appSettings.ts is used instead: empty by default (the bridge simply never
// connects until an admin fills this in from Settings), editable live with no reinstall needed.
export interface EndpointBridgeConfig {
  apiBaseUrl: string
  apiToken: string
}

const EMPTY_CONFIG: EndpointBridgeConfig = { apiBaseUrl: '', apiToken: '' }

function configPath(): string {
  const dir = app.getPath('userData')
  if (!existsSync(dir)) mkdirSync(dir, { recursive: true })
  return join(dir, 'endpoint-bridge-config.json')
}

export class EndpointBridgeConfigService {
  private path: string
  private config: EndpointBridgeConfig
  private listeners: Array<(config: EndpointBridgeConfig) => void> = []

  constructor() {
    this.path = configPath()
    this.config = this.load()
  }

  private load(): EndpointBridgeConfig {
    if (!existsSync(this.path)) return { ...EMPTY_CONFIG }
    try {
      const json = JSON.parse(readFileSync(this.path, 'utf-8'))
      return {
        apiBaseUrl: typeof json.apiBaseUrl === 'string' ? json.apiBaseUrl.trim() : '',
        apiToken: typeof json.apiToken === 'string' ? json.apiToken.trim() : ''
      }
    } catch {
      return { ...EMPTY_CONFIG }
    }
  }

  private persist(): void {
    writeFileSync(this.path, JSON.stringify(this.config), 'utf-8')
  }

  get(): EndpointBridgeConfig {
    return this.config
  }

  set(next: EndpointBridgeConfig): EndpointBridgeConfig {
    this.config = {
      apiBaseUrl: next.apiBaseUrl.trim().replace(/\/$/, ''),
      apiToken: next.apiToken.trim()
    }
    this.persist()
    this.listeners.forEach((cb) => cb(this.config))
    return this.config
  }

  onChanged(cb: (config: EndpointBridgeConfig) => void): () => void {
    this.listeners.push(cb)
    return () => {
      this.listeners = this.listeners.filter((l) => l !== cb)
    }
  }
}
