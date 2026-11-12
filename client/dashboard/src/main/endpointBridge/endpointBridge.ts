import WebSocket from 'ws'
import type { InstalledProgram } from '@shared/systemInfo'
import type { MonitoringService } from '../monitoring'
import { eventsToCsv } from '../monitoring/logExporter'
import { getHardwareInfo } from '../systemInfo/systemInfoService'
import { forwardRemoteConfig, isRemoteConfigFrame, readRustDeskId } from '../remoteSupport/remoteSupport'
import type { EndpointBridgeConfigService } from './endpointBridgeConfig'

// Persistent connection to the central FastAPI backend's `/api/endpoint/ws` -- see CLAUDE.md
// "Endpoint Control" Phase 3, redesigned. Opened once and left open (near-silent while idle, a
// small keepalive ping only) instead of polling on an interval, specifically to avoid the
// "background process making a fixed-interval outbound call" pattern AV/EDR heuristics flag as
// beaconing regardless of payload -- the concern that superseded the first Phase 3 attempt (a
// .NET LocalSystem service polling HTTP every 30s). Running this from the dashboard (a normal
// user-mode Electron app, only alive while someone is logged in) rather than from
// process-control-service (LocalSystem, always running from boot) is a smaller version of the
// same red flag, on top of the dashboard already owning both things a device needs to answer with
// (LogStore's richer activity categories, and ProcessControlService's Pause Review diff).
const RECONNECT_BASE_MS = 3_000
const RECONNECT_MAX_MS = 60_000
const PING_INTERVAL_MS = 25_000
// Re-reads the service's local status file (no network) and reports the RustDesk ID only when it
// changed -- it can change after RustDesk is installed/updated or registers with a new server.
const REMOTE_ID_CHECK_MS = 60_000

interface ExportRequestMessage {
  type: 'export_request'
  exportId: number
  dateFrom: string
  dateTo: string
}

function isExportRequest(msg: unknown): msg is ExportRequestMessage {
  return !!msg && typeof msg === 'object' && (msg as { type?: unknown }).type === 'export_request'
}

export class EndpointBridge {
  private config: EndpointBridgeConfigService
  private monitoringService: MonitoringService
  private ws: WebSocket | null = null
  private serial: string | null = null
  private reconnectAttempt = 0
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null
  private pingTimer: ReturnType<typeof setInterval> | null = null
  private remoteIdTimer: ReturnType<typeof setInterval> | null = null
  private reportedRemoteId = ''
  private stopped = true

  // Read on every successful (re)connect to send an immediate `status` report -- see
  // reportEnforcementStatus() below for the other, live-update half of this. Passed in as a
  // getter rather than a value so a reconnect always reports Process Control's *current* state,
  // not whatever it was when EndpointBridge was constructed.
  private getEnforcementStatus: () => boolean

  constructor(
    config: EndpointBridgeConfigService,
    monitoringService: MonitoringService,
    getEnforcementStatus: () => boolean
  ) {
    this.config = config
    this.monitoringService = monitoringService
    this.getEnforcementStatus = getEnforcementStatus
    this.config.onChanged(() => this.reconnectNow())
  }

  start(): void {
    this.stopped = false
    void this.connect()
  }

  stop(): void {
    this.stopped = true
    this.clearTimers()
    this.ws?.removeAllListeners()
    this.ws?.close()
    this.ws = null
  }

  /** Called from main/index.ts on a Process Control enable transition (empty added/removed -- see
   * that call site) and on every onPauseReviewReady diff. A no-op when the bridge isn't configured
   * or isn't currently connected -- there is deliberately no local queue/retry for this: it's a
   * best-effort informational report, and the next such event will report the state as of then,
   * not a debt that needs to be caught up on later. */
  reportInstallActivity(added: InstalledProgram[], removed: InstalledProgram[]): void {
    this.send({ type: 'install_activity', added, removed })
  }

  /** Read-only visibility for a Manager, not remote control -- see CLAUDE.md "Endpoint Control"
   * per-device enforcement status. Call whenever Process Control's own enabled state changes
   * (main/index.ts wires this to processControlService.onStatusChanged); the getter passed into
   * the constructor covers the "just (re)connected" case so a fresh connection always reports
   * current truth without this needing to be called explicitly on every connect too. */
  reportEnforcementStatus(enabled: boolean): void {
    this.send({ type: 'status', enabled })
  }

  private reconnectNow(): void {
    if (this.stopped) return
    this.clearTimers()
    this.serial = null // config changed -- re-resolve identity too, cheap either way
    this.ws?.removeAllListeners()
    this.ws?.close()
    this.ws = null
    this.reconnectAttempt = 0
    void this.connect()
  }

  private clearTimers(): void {
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer)
      this.reconnectTimer = null
    }
    if (this.pingTimer) {
      clearInterval(this.pingTimer)
      this.pingTimer = null
    }
    if (this.remoteIdTimer) {
      clearInterval(this.remoteIdTimer)
      this.remoteIdTimer = null
    }
  }

  private reportRemoteId(force: boolean): void {
    const id = readRustDeskId()
    if (!id || (!force && id === this.reportedRemoteId)) return
    this.reportedRemoteId = id
    this.send({ type: 'remote_info', rustdeskId: id })
  }

  private send(payload: Record<string, unknown>): void {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(payload))
    }
  }

  private async connect(): Promise<void> {
    if (this.stopped) return
    const { apiBaseUrl, apiToken } = this.config.get()
    if (!apiBaseUrl) {
      this.scheduleReconnect()
      return
    }
    if (!this.serial) {
      const hardware = await getHardwareInfo()
      this.serial = hardware?.serialNumber || null
    }
    if (!this.serial) {
      // No serial yet (WMI not ready, or this machine hasn't synced through the collector at
      // all) -- try again on the normal backoff rather than spinning tightly.
      this.scheduleReconnect()
      return
    }
    if (this.stopped) return

    const wsUrl =
      apiBaseUrl.replace(/^http/i, 'ws') +
      `/api/endpoint/ws?serial=${encodeURIComponent(this.serial)}&token=${encodeURIComponent(apiToken)}`

    const ws = new WebSocket(wsUrl)
    this.ws = ws

    ws.on('open', () => {
      this.reconnectAttempt = 0
      this.pingTimer = setInterval(() => this.send({ type: 'ping' }), PING_INTERVAL_MS)
      this.reportEnforcementStatus(this.getEnforcementStatus())
      this.reportRemoteId(true)
      this.remoteIdTimer = setInterval(() => this.reportRemoteId(false), REMOTE_ID_CHECK_MS)
    })

    ws.on('message', (data) => {
      let msg: unknown
      try {
        msg = JSON.parse(data.toString())
      } catch {
        return
      }
      if (isExportRequest(msg)) void this.handleExportRequest(msg)
      else if (isRemoteConfigFrame(msg)) forwardRemoteConfig(msg)
    })

    ws.on('close', () => this.handleDisconnect(ws))
    // 'close' always follows 'error' for a ws client socket -- reconnect scheduling lives in
    // handleDisconnect() so a failed attempt doesn't schedule two reconnects at once.
    ws.on('error', () => {})
  }

  private handleDisconnect(ws: WebSocket): void {
    if (this.ws !== ws) return // a newer connection already replaced this one (reconnectNow())
    if (this.pingTimer) {
      clearInterval(this.pingTimer)
      this.pingTimer = null
    }
    if (this.remoteIdTimer) {
      clearInterval(this.remoteIdTimer)
      this.remoteIdTimer = null
    }
    this.ws = null
    this.scheduleReconnect()
  }

  private scheduleReconnect(): void {
    if (this.stopped) return
    const delay = Math.min(RECONNECT_BASE_MS * 2 ** this.reconnectAttempt, RECONNECT_MAX_MS)
    this.reconnectAttempt += 1
    this.reconnectTimer = setTimeout(() => void this.connect(), delay)
  }

  private async handleExportRequest(msg: ExportRequestMessage): Promise<void> {
    try {
      const dateFrom = new Date(`${msg.dateFrom}T00:00:00.000Z`).getTime()
      const dateTo = new Date(`${msg.dateTo}T23:59:59.999Z`).getTime()
      const csv = eventsToCsv(this.monitoringService.getEventsInRange(dateFrom, dateTo))
      this.send({ type: 'export_result', exportId: msg.exportId, csv })
    } catch (err) {
      this.send({ type: 'export_result', exportId: msg.exportId, error: String(err) })
    }
  }
}
