import type { ProcessBlockedEvent } from './processControl'

export type SystemEventSubtype =
  | 'app-start'
  | 'app-quit'
  | 'suspend'
  | 'resume'
  | 'lock-screen'
  | 'unlock-screen'
  | 'network-online'
  | 'network-offline'
  | 'system-startup'
  | 'system-shutdown'

export interface SystemEvent {
  id: string
  type: 'system'
  subtype: SystemEventSubtype
  timestamp: number
}

export interface AppSessionEvent {
  id: string
  type: 'app-session'
  appName: string
  windowTitle: string
  startedAt: number
  endedAt: number
  durationMs: number
}

/** A file/document surfaced in Windows' own "Recent Items" shell folder
 * (`app.getPath('recent')`) - detected by polling that folder's .lnk shortcuts for new or
 * updated ones, using the shortcut's own last-modified time as the "opened at" timestamp. Only
 * the filename is available this way (not the full original path - that would need parsing the
 * .lnk's binary shell-link data, which this doesn't do). */
export interface FileOpenedEvent {
  id: string
  type: 'file-opened'
  fileName: string
  timestamp: number
}

/** A USB mass-storage device's arrival/removal, detected by polling connected devices and
 * diffing against the previous poll - see activityHistoryTracker.ts. `timestamp` is when this
 * was *detected*, not necessarily the exact hardware event moment (a polling-based MVP
 * tradeoff, same as appUsageTracker.ts's foreground-window polling). */
export interface UsbDeviceEvent {
  id: string
  type: 'usb-device'
  action: 'connected' | 'disconnected'
  deviceName: string
  timestamp: number
}

export type LogEvent = SystemEvent | AppSessionEvent | ProcessBlockedEvent | FileOpenedEvent | UsbDeviceEvent

export interface AppUsageSummary {
  appName: string
  totalDurationMs: number
  sessionCount: number
}

export type RetentionUnit = 'days' | 'months' | 'years'

export interface RetentionSettings {
  value: number
  unit: RetentionUnit
}

export const DEFAULT_RETENTION_SETTINGS: RetentionSettings = { value: 3, unit: 'years' }

export interface SystemStatus {
  appStartedAt: number
  networkOnline: boolean
  lastSuspendAt: number | null
  lastResumeAt: number | null
}

export interface LogStorageInfo {
  totalBytes: number
  fileCount: number
}

export type LogEventCategory = 'system' | 'app-session' | 'process-blocked' | 'file-opened' | 'usb-device'

export interface ExportLogsRequest {
  startMs: number
  endMs: number
  format: 'json' | 'csv'
  categories: LogEventCategory[]
  /** Bundles the installed-programs inventory into the same export file - see LogsPage.tsx. */
  includeInstalledPrograms?: boolean
}

export interface ExportLogsResult {
  ok: boolean
  path?: string
  error?: string
}

export interface ClearLogsResult {
  ok: boolean
  error?: 'invalid_password' | 'locked_out'
  lockedOutUntil?: number
}

export interface MonitoringApi {
  getSystemStatus: () => Promise<SystemStatus>
  getRecentEvents: (limit?: number) => Promise<LogEvent[]>
  getEventsInRange: (startMs: number, endMs: number) => Promise<LogEvent[]>
  getAppUsageToday: () => Promise<AppUsageSummary[]>
  getRetentionSettings: () => Promise<RetentionSettings>
  setRetentionSettings: (settings: RetentionSettings) => Promise<void>
  getLogStorageInfo: () => Promise<LogStorageInfo>
  /** Requires the admin password whenever one has been set - see settingsPage's clear-logs flow. */
  clearAllLogs: (password: string) => Promise<ClearLogsResult>
  exportLogs: (request: ExportLogsRequest) => Promise<ExportLogsResult>
  onEvent: (cb: (event: LogEvent) => void) => () => void
}
