import { execFile } from 'child_process'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'fs'
import { join } from 'path'
import type { UsbControlActivation, UsbControlRules, UsbControlStatus } from '@shared/usbControl'
import { DEFAULT_USB_CONTROL_RULES } from '@shared/usbControl'

const POLL_INTERVAL_MS = 3_000
const HEARTBEAT_FRESH_MS = 10_000

// Same pattern as ProcessControlService: the actual registry enforcement runs in the
// process-control-service .NET Windows Service (as LocalSystem, in UsbPolicyWorker.cs) since
// writing to HKLM\SOFTWARE\Policies requires admin rights this unprivileged dashboard doesn't
// have. The two sides share policy.json/heartbeat.json under ProgramData.
function usbControlDataDir(): string {
  const programData = process.env.ProgramData ?? 'C:\\ProgramData'
  return join(programData, 'ITAssetSync', 'UsbControl')
}

export class UsbControlService {
  private dir: string
  private policyPath: string
  private heartbeatPath: string

  private rules: UsbControlRules
  private activation: UsbControlActivation = 'inactive'
  private pollTimer: ReturnType<typeof setInterval> | null = null

  private statusListeners: Array<(status: UsbControlStatus) => void> = []

  constructor() {
    this.dir = usbControlDataDir()
    if (!existsSync(this.dir)) {
      mkdirSync(this.dir, { recursive: true })
      this.grantAuthenticatedUsersAccess()
    }
    this.policyPath = join(this.dir, 'policy.json')
    this.heartbeatPath = join(this.dir, 'heartbeat.json')
    this.rules = this.loadRules()
    this.persistRules()
  }

  private grantAuthenticatedUsersAccess(): void {
    const env = { ...process.env }
    delete env.ELECTRON_RUN_AS_NODE
    execFile('icacls.exe', [this.dir, '/grant', '*S-1-5-11:(OI)(CI)M'], { env }, () => {
      // ignore failures - if this process created the folder, it already owns it
    })
  }

  private loadRules(): UsbControlRules {
    if (!existsSync(this.policyPath)) return { ...DEFAULT_USB_CONTROL_RULES }
    try {
      const json = JSON.parse(readFileSync(this.policyPath, 'utf-8'))
      return { ...DEFAULT_USB_CONTROL_RULES, ...json }
    } catch {
      return { ...DEFAULT_USB_CONTROL_RULES }
    }
  }

  private persistRules(): void {
    writeFileSync(this.policyPath, JSON.stringify(this.rules), 'utf-8')
  }

  private setActivation(next: UsbControlActivation): void {
    if (this.activation === next) return
    this.activation = next
    this.statusListeners.forEach((cb) => cb(this.getStatus()))
  }

  getStatus(): UsbControlStatus {
    return { activation: this.activation, rules: this.rules }
  }

  onStatusChanged(cb: (status: UsbControlStatus) => void): () => void {
    this.statusListeners.push(cb)
    return () => {
      this.statusListeners = this.statusListeners.filter((l) => l !== cb)
    }
  }

  start(): void {
    this.pollTimer = setInterval(() => this.pollHeartbeat(), POLL_INTERVAL_MS)
    this.pollHeartbeat()
  }

  stop(): void {
    if (this.pollTimer) clearInterval(this.pollTimer)
  }

  updateRules(rules: UsbControlRules): UsbControlStatus {
    this.rules = rules
    this.persistRules()
    return this.getStatus()
  }


  private pollHeartbeat(): void {
    if (this.rules.mode === 'allow') {
      this.setActivation('inactive')
      return
    }
    if (!existsSync(this.heartbeatPath)) {
      this.setActivation('failed')
      return
    }
    try {
      const heartbeat = JSON.parse(readFileSync(this.heartbeatPath, 'utf-8')) as {
        state: string
        updatedAt: number
      }
      const fresh = Date.now() - heartbeat.updatedAt < HEARTBEAT_FRESH_MS
      this.setActivation(fresh && heartbeat.state === 'active' ? 'active' : 'failed')
    } catch {
      // A torn write mid-read - leave activation as-is rather than flapping to 'failed'.
    }
  }
}
