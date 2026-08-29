import { existsSync, readFileSync, writeFileSync } from 'fs'
import { join } from 'path'
import type { SystemEvent, SystemEventSubtype } from '@shared/monitoring'
import { LogStore, createEventId } from './logStore'

function monitoringRelayPath(): string {
  const programData = process.env.ProgramData ?? 'C:\\ProgramData'
  return join(programData, 'ITAssetSync', 'Monitoring', 'events.jsonl')
}

// Drains the plaintext relay SystemMonitorWorker.cs (the Windows Service) writes suspend/
// resume/network events to, converting each line into a proper encrypted LogEvent - same
// pattern as ProcessControlService.pollEvents().
export class SystemMonitorRelay {
  private eventsPath = monitoringRelayPath()
  private logStore: LogStore
  private onEvent: (event: SystemEvent) => void

  constructor(logStore: LogStore, onEvent: (event: SystemEvent) => void) {
    this.logStore = logStore
    this.onEvent = onEvent
  }

  poll(): void {
    if (!existsSync(this.eventsPath)) return
    let raw: string
    try {
      raw = readFileSync(this.eventsPath, 'utf-8')
    } catch {
      return
    }
    if (!raw.trim()) return

    try {
      writeFileSync(this.eventsPath, '', 'utf-8')
    } catch {
      return
    }

    const lines = raw.split('\n').filter(Boolean)
    for (const line of lines) {
      try {
        const parsed = JSON.parse(line) as { subtype: SystemEventSubtype; timestamp: number }
        const event: SystemEvent = {
          id: createEventId(),
          type: 'system',
          subtype: parsed.subtype,
          timestamp: parsed.timestamp
        }
        this.logStore.append(event)
        this.onEvent(event)
      } catch {
        // skip malformed line (e.g. a torn write) rather than losing the whole batch
      }
    }
  }
}
