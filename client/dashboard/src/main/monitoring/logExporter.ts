import type { LogEvent } from '@shared/monitoring'

function eventTimestamp(event: LogEvent): number {
  return event.type === 'app-session' ? event.endedAt : event.timestamp
}

function csvEscape(value: string): string {
  if (value.includes(',') || value.includes('"') || value.includes('\n')) {
    return `"${value.replace(/"/g, '""')}"`
  }
  return value
}

const CSV_COLUMNS = [
  'timestamp',
  'category',
  'subtype',
  'appName',
  'windowTitle',
  'durationMs',
  'processName',
  'path',
  'commandLine',
  'reason',
  'fileName',
  'deviceName',
  'action'
] as const

function toRow(event: LogEvent): Record<(typeof CSV_COLUMNS)[number], string> {
  const base = {
    timestamp: new Date(eventTimestamp(event)).toISOString(),
    category: event.type,
    subtype: '',
    appName: '',
    windowTitle: '',
    durationMs: '',
    processName: '',
    path: '',
    commandLine: '',
    reason: '',
    fileName: '',
    deviceName: '',
    action: ''
  }
  if (event.type === 'system') {
    return { ...base, subtype: event.subtype }
  }
  if (event.type === 'app-session') {
    return {
      ...base,
      appName: event.appName,
      windowTitle: event.windowTitle,
      durationMs: String(event.durationMs)
    }
  }
  if (event.type === 'process-blocked') {
    return {
      ...base,
      processName: event.processName,
      path: event.path ?? '',
      commandLine: event.commandLine ?? '',
      reason: event.reason
    }
  }
  if (event.type === 'file-opened') {
    return { ...base, fileName: event.fileName }
  }
  return { ...base, deviceName: event.deviceName, action: event.action }
}

export function eventsToCsv(events: LogEvent[]): string {
  const lines = [CSV_COLUMNS.join(',')]
  for (const event of events) {
    const row = toRow(event)
    lines.push(CSV_COLUMNS.map((col) => csvEscape(row[col])).join(','))
  }
  return lines.join('\n')
}

export function eventsToJson(events: LogEvent[]): string {
  return JSON.stringify(events, null, 2)
}
