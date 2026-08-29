import { app } from 'electron'
import { execFile } from 'child_process'
import { readdirSync, statSync } from 'fs'
import { join } from 'path'
import type { LogEvent, SystemEvent } from '@shared/monitoring'
import { LogStore, createEventId } from './logStore'

const EVENT_LOG_POLL_INTERVAL_MS = 60_000
const USB_POLL_INTERVAL_MS = 10_000
const RECENT_FILES_POLL_INTERVAL_MS = 30_000
// How far back to catch up on system startup/shutdown history the first time this runs -
// bounded so a machine that's been up for months doesn't matter, but a reboot that happened
// while the dashboard wasn't running still gets picked up.
const EVENT_LOG_CATCHUP_MS = 24 * 60 * 60 * 1000
// Recent-items .lnk files can be years old - only backfill/log ones genuinely touched recently,
// so a first run doesn't dump a huge burst of ancient history.
const RECENT_FILES_MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000

function powershellEnv(): NodeJS.ProcessEnv {
  const env = { ...process.env }
  delete env.ELECTRON_RUN_AS_NODE
  return env
}

// Windows logs Event ID 6005 (EventLog service started, i.e. this boot) and 6006 (EventLog
// service stopped, i.e. a clean shutdown was requested) to the System log by default - no audit
// policy changes needed, unlike logon/logoff auditing (Security log, off by default), which is
// deliberately not attempted here.
function buildSystemEventLogScript(sinceIso: string): string {
  return `
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
try {
  $since = [DateTime]::Parse('${sinceIso}')
  $events = Get-WinEvent -FilterHashtable @{LogName='System'; Id=6005,6006; StartTime=$since} -ErrorAction Stop |
    Sort-Object TimeCreated
  $events | ForEach-Object { [PSCustomObject]@{ id = $_.Id; time = $_.TimeCreated.ToUniversalTime().ToString('o') } } |
    ConvertTo-Json -Compress -AsArray
} catch {
  '[]'
}
`
}

// Same USBSTOR-filtered Win32_PnPEntity query previously used for the (now-removed) USB
// whitelist device picker - reused here purely for connect/disconnect history instead.
const LIST_USB_DEVICES_SCRIPT = `
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$devices = @(Get-CimInstance Win32_PnPEntity | Where-Object { $_.PNPDeviceID -like 'USBSTOR\\*' } | ForEach-Object {
  [PSCustomObject]@{ hardwareId = ($_.HardwareID | Select-Object -First 1); model = $_.Name }
})
ConvertTo-Json -InputObject $devices -Compress
`

interface SystemEventLogEntry {
  id: number
  time: string
}

interface UsbDeviceInfo {
  hardwareId: string
  model: string
}

// Polls three separate Windows-native sources for a LastActivityView-style history that this
// app doesn't otherwise capture on its own: system startup/shutdown (Event Log), recently
// opened files (the shell's own "Recent Items" folder), and USB mass-storage arrival/removal
// (WMI). Deliberately excludes Windows logon/logoff - that needs Security-log auditing enabled
// (off by default), which this doesn't attempt to turn on.
export class ActivityHistoryTracker {
  private logStore: LogStore
  private onEvent: (event: LogEvent) => void

  private eventLogTimer: ReturnType<typeof setInterval> | null = null
  private usbTimer: ReturnType<typeof setInterval> | null = null
  private recentFilesTimer: ReturnType<typeof setInterval> | null = null

  private lastEventLogCheckMs = Date.now() - EVENT_LOG_CATCHUP_MS
  private eventLogPollInFlight = false

  private lastUsbDevices = new Map<string, string>()
  private usbDevicesInitialized = false
  private usbPollInFlight = false

  private lastSeenRecentFiles = new Map<string, number>()

  constructor(logStore: LogStore, onEvent: (event: LogEvent) => void) {
    this.logStore = logStore
    this.onEvent = onEvent
  }

  start(): void {
    this.pollSystemEventLog()
    this.eventLogTimer = setInterval(() => this.pollSystemEventLog(), EVENT_LOG_POLL_INTERVAL_MS)
    this.pollUsbDevices()
    this.usbTimer = setInterval(() => this.pollUsbDevices(), USB_POLL_INTERVAL_MS)
    this.pollRecentFiles()
    this.recentFilesTimer = setInterval(() => this.pollRecentFiles(), RECENT_FILES_POLL_INTERVAL_MS)
  }

  stop(): void {
    if (this.eventLogTimer) clearInterval(this.eventLogTimer)
    if (this.usbTimer) clearInterval(this.usbTimer)
    if (this.recentFilesTimer) clearInterval(this.recentFilesTimer)
  }

  private logSystemEvent(subtype: 'system-startup' | 'system-shutdown', timestamp: number): void {
    const event: SystemEvent = { id: createEventId(), type: 'system', subtype, timestamp }
    this.logStore.append(event)
    this.onEvent(event)
  }

  private pollSystemEventLog(): void {
    if (this.eventLogPollInFlight) return
    this.eventLogPollInFlight = true
    const sinceIso = new Date(this.lastEventLogCheckMs).toISOString()
    const checkedAt = Date.now()
    execFile(
      'powershell.exe',
      ['-NoProfile', '-NonInteractive', '-Command', buildSystemEventLogScript(sinceIso)],
      { env: powershellEnv(), timeout: 15_000 },
      (error, stdout) => {
        this.eventLogPollInFlight = false
        this.lastEventLogCheckMs = checkedAt
        if (error) return
        let entries: SystemEventLogEntry[]
        try {
          const parsed = JSON.parse(stdout.trim() || '[]')
          entries = Array.isArray(parsed) ? parsed : [parsed]
        } catch {
          return
        }
        for (const entry of entries) {
          const timestamp = new Date(entry.time).getTime()
          if (Number.isNaN(timestamp)) continue
          this.logSystemEvent(entry.id === 6005 ? 'system-startup' : 'system-shutdown', timestamp)
        }
      }
    )
  }

  private logFileOpened(fileName: string, timestamp: number): void {
    const event: LogEvent = { id: createEventId(), type: 'file-opened', fileName, timestamp }
    this.logStore.append(event)
    this.onEvent(event)
  }

  private pollRecentFiles(): void {
    const dir = app.getPath('recent')
    let entries: string[]
    try {
      entries = readdirSync(dir).filter((name) => name.toLowerCase().endsWith('.lnk'))
    } catch {
      return
    }
    const now = Date.now()
    for (const entry of entries) {
      let mtimeMs: number
      try {
        mtimeMs = statSync(join(dir, entry)).mtimeMs
      } catch {
        continue
      }
      const seen = this.lastSeenRecentFiles.get(entry)
      if (seen !== undefined && mtimeMs <= seen) continue
      this.lastSeenRecentFiles.set(entry, mtimeMs)
      if (now - mtimeMs > RECENT_FILES_MAX_AGE_MS) continue
      this.logFileOpened(entry.replace(/\.lnk$/i, ''), mtimeMs)
    }
  }

  private logUsbDevice(action: 'connected' | 'disconnected', deviceName: string): void {
    const event: LogEvent = { id: createEventId(), type: 'usb-device', action, deviceName, timestamp: Date.now() }
    this.logStore.append(event)
    this.onEvent(event)
  }

  private pollUsbDevices(): void {
    if (this.usbPollInFlight) return
    this.usbPollInFlight = true
    execFile(
      'powershell.exe',
      ['-NoProfile', '-NonInteractive', '-Command', LIST_USB_DEVICES_SCRIPT],
      { env: powershellEnv(), timeout: 8_000 },
      (error, stdout) => {
        this.usbPollInFlight = false
        if (error) return
        let devices: UsbDeviceInfo[]
        try {
          const parsed = JSON.parse(stdout.trim() || '[]')
          devices = Array.isArray(parsed) ? parsed : [parsed]
        } catch {
          return
        }
        const current = new Map(devices.filter((d) => d.hardwareId).map((d) => [d.hardwareId, d.model]))
        if (this.usbDevicesInitialized) {
          for (const [id, model] of current) {
            if (!this.lastUsbDevices.has(id)) this.logUsbDevice('connected', model)
          }
          for (const [id, model] of this.lastUsbDevices) {
            if (!current.has(id)) this.logUsbDevice('disconnected', model)
          }
        }
        this.lastUsbDevices = current
        this.usbDevicesInitialized = true
      }
    )
  }
}
