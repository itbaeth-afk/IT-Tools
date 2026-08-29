import { powerMonitor } from 'electron'
import type { SystemEvent, SystemEventSubtype } from '@shared/monitoring'
import { LogStore, createEventId } from './logStore'

// Suspend/resume and network status are collected by the process-control-service Windows
// Service instead (see SystemMonitorWorker.cs) so they keep being recorded even while this
// dashboard is closed - see systemMonitorRelay.ts for the file relay that brings them in here.
// Lock-screen/unlock-screen stay here: reliably detecting another session's lock state from a
// Session-0 service needs WTSRegisterSessionNotification(NOTIFY_FOR_ALL_SESSIONS), which is
// unverified to work correctly from this service - Electron's powerMonitor already works
// correctly for the interactive session this dashboard runs in, so there was no reason to move it.
export class SystemMonitor {
  private logStore: LogStore
  private onEvent: (event: SystemEvent) => void
  private appStartedAt = Date.now()

  constructor(logStore: LogStore, onEvent: (event: SystemEvent) => void) {
    this.logStore = logStore
    this.onEvent = onEvent
  }

  private log(subtype: SystemEventSubtype): void {
    const event: SystemEvent = {
      id: createEventId(),
      type: 'system',
      subtype,
      timestamp: Date.now()
    }
    this.logStore.append(event)
    this.onEvent(event)
  }

  start(): void {
    this.log('app-start')
    powerMonitor.on('lock-screen', () => this.log('lock-screen'))
    powerMonitor.on('unlock-screen', () => this.log('unlock-screen'))
  }

  stop(): void {
    this.log('app-quit')
  }

  getAppStartedAt(): number {
    return this.appStartedAt
  }
}
