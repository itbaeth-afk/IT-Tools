import { networkInterfaces } from 'os'
import type {
  AppSessionEvent,
  AppUsageSummary,
  LogEvent,
  RetentionSettings,
  SystemEvent,
  SystemStatus
} from '@shared/monitoring'
import { LogStore } from './logStore'
import { MonitoringSettingsStore } from './settingsStore'
import { SystemMonitor } from './systemMonitor'
import { SystemMonitorRelay } from './systemMonitorRelay'
import { AppUsageTracker } from './appUsageTracker'
import { ActivityHistoryTracker } from './activityHistoryTracker'

const PRUNE_INTERVAL_MS = 60 * 60 * 1000
const RELAY_POLL_INTERVAL_MS = 3_000

function hasActiveNetworkInterface(): boolean {
  const interfaces = networkInterfaces()
  return Object.values(interfaces).some((addresses) =>
    (addresses ?? []).some((addr) => addr.family === 'IPv4' && !addr.internal)
  )
}

export class MonitoringService {
  private logStore = new LogStore()
  private settingsStore = new MonitoringSettingsStore()
  private systemMonitor: SystemMonitor
  private systemMonitorRelay: SystemMonitorRelay
  private appUsageTracker: AppUsageTracker
  private activityHistoryTracker: ActivityHistoryTracker
  private listeners: Array<(event: LogEvent) => void> = []
  private pruneTimer: ReturnType<typeof setInterval> | null = null
  private relayPollTimer: ReturnType<typeof setInterval> | null = null

  private networkOnline = hasActiveNetworkInterface()
  private lastSuspendAt: number | null = null
  private lastResumeAt: number | null = null

  constructor() {
    this.systemMonitor = new SystemMonitor(this.logStore, (event) => this.notify(event))
    this.systemMonitorRelay = new SystemMonitorRelay(this.logStore, (event) =>
      this.handleRelayedSystemEvent(event)
    )
    this.appUsageTracker = new AppUsageTracker(this.logStore, (event) => this.notify(event))
    this.activityHistoryTracker = new ActivityHistoryTracker(this.logStore, (event) => this.notify(event))
    this.restoreStatusFromHistory()
  }

  private restoreStatusFromHistory(): void {
    const recent = this.logStore.getRecentEvents(100).filter((e): e is SystemEvent => e.type === 'system')
    for (const event of recent) {
      if (event.subtype === 'network-online' || event.subtype === 'network-offline') {
        this.networkOnline = event.subtype === 'network-online'
        break
      }
    }
    for (const event of recent) {
      if (event.subtype === 'suspend') {
        this.lastSuspendAt = event.timestamp
        break
      }
    }
    for (const event of recent) {
      if (event.subtype === 'resume') {
        this.lastResumeAt = event.timestamp
        break
      }
    }
  }

  private handleRelayedSystemEvent(event: SystemEvent): void {
    if (event.subtype === 'network-online') this.networkOnline = true
    else if (event.subtype === 'network-offline') this.networkOnline = false
    else if (event.subtype === 'suspend') this.lastSuspendAt = event.timestamp
    else if (event.subtype === 'resume') this.lastResumeAt = event.timestamp
    this.notify(event)
  }

  private notify(event: LogEvent): void {
    this.listeners.forEach((cb) => cb(event))
  }

  onEvent(cb: (event: LogEvent) => void): () => void {
    this.listeners.push(cb)
    return () => {
      this.listeners = this.listeners.filter((l) => l !== cb)
    }
  }

  start(): void {
    this.systemMonitor.start()
    this.appUsageTracker.start()
    this.activityHistoryTracker.start()
    this.logStore.pruneOlderThan(this.settingsStore.get())
    this.pruneTimer = setInterval(() => {
      this.logStore.pruneOlderThan(this.settingsStore.get())
    }, PRUNE_INTERVAL_MS)
    this.relayPollTimer = setInterval(() => this.systemMonitorRelay.poll(), RELAY_POLL_INTERVAL_MS)
    this.systemMonitorRelay.poll()
  }

  stop(): void {
    this.systemMonitor.stop()
    this.appUsageTracker.stop()
    this.activityHistoryTracker.stop()
    if (this.pruneTimer) clearInterval(this.pruneTimer)
    if (this.relayPollTimer) clearInterval(this.relayPollTimer)
  }

  getSystemStatus(): SystemStatus {
    return {
      appStartedAt: this.systemMonitor.getAppStartedAt(),
      networkOnline: this.networkOnline,
      lastSuspendAt: this.lastSuspendAt,
      lastResumeAt: this.lastResumeAt
    }
  }

  getRecentEvents(limit?: number): LogEvent[] {
    return this.logStore.getRecentEvents(limit)
  }

  getEventsInRange(startMs: number, endMs: number): LogEvent[] {
    return this.logStore.getEventsInRange(startMs, endMs)
  }

  getAppUsageToday(): AppUsageSummary[] {
    const startOfDay = new Date()
    startOfDay.setHours(0, 0, 0, 0)
    const sessions = this.logStore
      .getEventsSince(startOfDay.getTime())
      .filter((e): e is AppSessionEvent => e.type === 'app-session')

    const totals = new Map<string, { totalDurationMs: number; sessionCount: number }>()
    for (const session of sessions) {
      const entry = totals.get(session.appName) ?? { totalDurationMs: 0, sessionCount: 0 }
      entry.totalDurationMs += session.durationMs
      entry.sessionCount += 1
      totals.set(session.appName, entry)
    }
    return [...totals.entries()]
      .map(([appName, { totalDurationMs, sessionCount }]) => ({ appName, totalDurationMs, sessionCount }))
      .sort((a, b) => b.totalDurationMs - a.totalDurationMs)
  }

  getRetentionSettings(): RetentionSettings {
    return this.settingsStore.get()
  }

  setRetentionSettings(settings: RetentionSettings): void {
    this.settingsStore.set(settings)
    this.logStore.pruneOlderThan(settings)
  }

  getLogStorageInfo(): { totalBytes: number; fileCount: number } {
    return this.logStore.getStorageInfo()
  }

  clearAllLogs(): void {
    this.logStore.clearAll()
  }
}
