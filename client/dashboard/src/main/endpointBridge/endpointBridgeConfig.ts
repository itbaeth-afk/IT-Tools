import { app, safeStorage } from 'electron'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'fs'
import { join } from 'path'

// Where this specific dashboard install should report to, and the shared secret it
// authenticates with -- see CLAUDE.md "Endpoint Control" Phase 3, redesigned, and "Endpoint
// Smart Guard: single unified program" -> "Generate Api Key". The only way this ever gets
// populated is importing the .itkey file a Manager downloads from the web Settings page's
// "Generate Api Key" card -- there is no manual URL/token entry form, and the real token value
// never round-trips back out to the renderer once saved (see EndpointBridgeConfigView).
export interface EndpointBridgeConfig {
  apiBaseUrl: string
  apiToken: string
}

// See @shared/api's EndpointBridgeConfigView doc comment -- the real apiToken must never reach
// the renderer once saved, not even to redisplay it. Only get() (main-process consumers:
// assetSyncClient, EndpointBridge itself) sees the real value; getView() is what the IPC layer
// actually exposes.
export interface EndpointBridgeConfigView {
  apiBaseUrl: string
  hasApiToken: boolean
}

const EMPTY_CONFIG: EndpointBridgeConfig = { apiBaseUrl: '', apiToken: '' }

function configPath(): string {
  const dir = app.getPath('userData')
  if (!existsSync(dir)) mkdirSync(dir, { recursive: true })
  return join(dir, 'endpoint-bridge-config.bin')
}

export class EndpointBridgeConfigService {
  private path: string
  private config: EndpointBridgeConfig
  private listeners: Array<(config: EndpointBridgeConfig) => void> = []

  constructor() {
    this.path = configPath()
    this.config = this.load()
  }

  // Encrypted at rest via safeStorage (Windows DPAPI, tied to this Windows user account) -- same
  // mechanism LockManager/LogStore already use for the lock password / log encryption key. This
  // stops a plain copy of the config file (backup, USB stick, another machine) from handing over
  // a readable token; it does not protect against something with a live, decryption-capable
  // session on this exact machine/user account, which is a different threat this can't address.
  private load(): EndpointBridgeConfig {
    if (!existsSync(this.path)) return { ...EMPTY_CONFIG }
    try {
      const raw = readFileSync(this.path)
      const plaintext = safeStorage.isEncryptionAvailable()
        ? safeStorage.decryptString(raw)
        : raw.toString('utf-8')
      const json = JSON.parse(plaintext)
      return {
        apiBaseUrl: typeof json.apiBaseUrl === 'string' ? json.apiBaseUrl.trim() : '',
        apiToken: typeof json.apiToken === 'string' ? json.apiToken.trim() : ''
      }
    } catch {
      // Missing, corrupted, or encrypted under a since-changed safeStorage backend (e.g. DPAPI
      // became unavailable) -- treat as "nothing imported yet" rather than crashing every read.
      return { ...EMPTY_CONFIG }
    }
  }

  private persist(): void {
    const plaintext = JSON.stringify(this.config)
    const encoded = safeStorage.isEncryptionAvailable()
      ? safeStorage.encryptString(plaintext)
      : Buffer.from(plaintext, 'utf-8')
    writeFileSync(this.path, encoded)
  }

  /** Real value -- main-process consumers only (assetSyncClient, EndpointBridge's websocket
   * connection). Never expose this to the renderer. */
  get(): EndpointBridgeConfig {
    return this.config
  }

  getView(): EndpointBridgeConfigView {
    return { apiBaseUrl: this.config.apiBaseUrl, hasApiToken: !!this.config.apiToken }
  }

  setFromKeyFile(next: EndpointBridgeConfig): EndpointBridgeConfigView {
    this.config = {
      apiBaseUrl: next.apiBaseUrl.trim().replace(/\/$/, ''),
      apiToken: next.apiToken.trim()
    }
    this.persist()
    this.listeners.forEach((cb) => cb(this.config))
    return this.getView()
  }

  onChanged(cb: (config: EndpointBridgeConfig) => void): () => void {
    this.listeners.push(cb)
    return () => {
      this.listeners = this.listeners.filter((l) => l !== cb)
    }
  }
}
