import { contextBridge, ipcRenderer, shell } from 'electron'
import type { AppApi, ImportApiKeyFileResult, LockStatus } from '@shared/api'
import type { ClearLogsResult, ExportLogsRequest, LogEvent, RetentionSettings } from '@shared/monitoring'
import type {
  LearningSessionStatus,
  PauseReviewResult,
  ProcessBlockedEvent,
  ProcessControlRules,
  ProcessControlStatus
} from '@shared/processControl'
import type { UsbControlRules, UsbControlStatus } from '@shared/usbControl'
import type { AssetSubmitData } from '@shared/assetSync'
import type { WindowsSettingDeepLink, WingetDoneResult } from '@shared/windowsSetting'

const api: AppApi = {
  openExternal: (url: string) => shell.openExternal(url),
  lock: {
    getStatus: () => ipcRenderer.invoke('lock:get-status'),
    setInitialPassword: (password: string) => ipcRenderer.invoke('lock:set-initial-password', password),
    finishSetup: () => ipcRenderer.invoke('lock:finish-setup'),
    changePassword: (currentPassword: string, newPassword: string) =>
      ipcRenderer.invoke('lock:change-password', currentPassword, newPassword),
    unlock: (password: string) => ipcRenderer.invoke('lock:unlock', password),
    lockNow: () => ipcRenderer.invoke('lock:lock-now'),
    logout: () => ipcRenderer.invoke('lock:logout'),
    onStatusChanged: (cb: (status: LockStatus) => void) => {
      const listener = (_event: Electron.IpcRendererEvent, status: LockStatus): void => cb(status)
      ipcRenderer.on('lock:status-changed', listener)
      return () => ipcRenderer.removeListener('lock:status-changed', listener)
    },
    onProcessControlNagNeeded: (cb: () => void) => {
      const listener = (): void => cb()
      ipcRenderer.on('lock:process-control-nag-needed', listener)
      return () => ipcRenderer.removeListener('lock:process-control-nag-needed', listener)
    },
    acknowledgeProcessControlNag: (dontShowAgain: boolean) =>
      ipcRenderer.invoke('lock:acknowledge-process-control-nag', dontShowAgain),
    resetPasswordWithRecoveryCode: (code: string, newPassword: string) =>
      ipcRenderer.invoke('lock:reset-password-with-recovery-code', code, newPassword),
    regenerateRecoveryCode: (currentPassword: string) =>
      ipcRenderer.invoke('lock:regenerate-recovery-code', currentPassword),
    saveRecoveryCodeFile: (code: string) => ipcRenderer.invoke('lock:save-recovery-code-file', code),
    readRecoveryCodeFile: () => ipcRenderer.invoke('lock:read-recovery-code-file'),
    onExitConfirmNeeded: (cb: () => void) => {
      const listener = (): void => cb()
      ipcRenderer.on('lock:exit-confirm-needed', listener)
      return () => ipcRenderer.removeListener('lock:exit-confirm-needed', listener)
    },
    confirmExit: (password: string) => ipcRenderer.invoke('lock:confirm-exit', password),
    dismissExitConfirm: () => ipcRenderer.send('lock:exit-confirm-dismissed')
  },
  monitoring: {
    getSystemStatus: () => ipcRenderer.invoke('monitoring:get-system-status'),
    getRecentEvents: (limit?: number) => ipcRenderer.invoke('monitoring:get-recent-events', limit),
    getEventsInRange: (startMs: number, endMs: number) =>
      ipcRenderer.invoke('monitoring:get-events-in-range', startMs, endMs),
    getAppUsageToday: () => ipcRenderer.invoke('monitoring:get-app-usage-today'),
    getRetentionSettings: () => ipcRenderer.invoke('monitoring:get-retention-settings'),
    setRetentionSettings: (settings: RetentionSettings) =>
      ipcRenderer.invoke('monitoring:set-retention-settings', settings),
    getLogStorageInfo: () => ipcRenderer.invoke('monitoring:get-log-storage-info'),
    clearAllLogs: (password: string): Promise<ClearLogsResult> =>
      ipcRenderer.invoke('monitoring:clear-all-logs', password),
    exportLogs: (request: ExportLogsRequest) => ipcRenderer.invoke('monitoring:export-logs', request),
    onEvent: (cb: (event: LogEvent) => void) => {
      const listener = (_event: Electron.IpcRendererEvent, logEvent: LogEvent): void => cb(logEvent)
      ipcRenderer.on('monitoring:event', listener)
      return () => ipcRenderer.removeListener('monitoring:event', listener)
    }
  },
  processControl: {
    getStatus: () => ipcRenderer.invoke('processControl:get-status'),
    enable: () => ipcRenderer.invoke('processControl:enable'),
    disable: (password: string) => ipcRenderer.invoke('processControl:disable', password),
    pause: (pauseOptionId: string, password: string) =>
      ipcRenderer.invoke('processControl:pause', pauseOptionId, password),
    onPauseConfirmNeeded: (cb: (pauseOptionId: string) => void) => {
      const listener = (_event: Electron.IpcRendererEvent, pauseOptionId: string): void => cb(pauseOptionId)
      ipcRenderer.on('processControl:pause-confirm-needed', listener)
      return () => ipcRenderer.removeListener('processControl:pause-confirm-needed', listener)
    },
    resumeNow: () => ipcRenderer.invoke('processControl:resume-now'),
    reaffirmProtection: () => ipcRenderer.invoke('processControl:reaffirm-protection'),
    getApprovedApplications: () => ipcRenderer.invoke('processControl:get-approved-applications'),
    refreshApprovedApplications: () => ipcRenderer.invoke('processControl:refresh-approved-applications'),
    getSnapshotHistory: () => ipcRenderer.invoke('processControl:get-snapshot-history'),
    getComponentsForApplication: (applicationId: string) =>
      ipcRenderer.invoke('processControl:get-components-for-application', applicationId),
    getPendingComponents: () => ipcRenderer.invoke('processControl:get-pending-components'),
    exportApprovedCatalog: () => ipcRenderer.invoke('processControl:export-approved-catalog'),
    importApprovedCatalog: () => ipcRenderer.invoke('processControl:import-approved-catalog'),
    excludeApprovedApplication: (name: string, publisher: string | null) =>
      ipcRenderer.invoke('processControl:exclude-approved-application', name, publisher),
    includeApprovedApplication: (name: string, publisher: string | null) =>
      ipcRenderer.invoke('processControl:include-approved-application', name, publisher),
    approveModifiedComponent: (componentId: string) =>
      ipcRenderer.invoke('processControl:approve-modified-component', componentId),
    approveModifiedComponents: (componentIds: string[]) =>
      ipcRenderer.invoke('processControl:approve-modified-components', componentIds),
    startLearningMode: (exePath: string) => ipcRenderer.invoke('processControl:start-learning-mode', exePath),
    stopLearningMode: () => ipcRenderer.invoke('processControl:stop-learning-mode'),
    onLearningSessionUpdate: (cb: (status: LearningSessionStatus) => void) => {
      const listener = (_event: Electron.IpcRendererEvent, status: LearningSessionStatus): void => cb(status)
      ipcRenderer.on('processControl:learning-session-update', listener)
      return () => ipcRenderer.removeListener('processControl:learning-session-update', listener)
    },
    approveLearnedComponents: (paths: string[]) =>
      ipcRenderer.invoke('processControl:approve-learned-components', paths),
    dismissPauseConfirm: () => ipcRenderer.send('processControl:pause-dismissed'),
    updateRules: (rules: ProcessControlRules) => ipcRenderer.invoke('processControl:update-rules', rules),
    allowAndRelaunch: (blockedEventId: string, password: string) =>
      ipcRenderer.invoke('processControl:allow-and-relaunch', blockedEventId, password),
    addAllowedApplication: (path: string) => ipcRenderer.invoke('processControl:add-allowed-application', path),
    addAllowedApplications: (paths: Array<string | null>) =>
      ipcRenderer.invoke('processControl:add-allowed-applications', paths),
    pickExecutablePath: () => ipcRenderer.invoke('processControl:pick-executable'),
    onPauseReviewReady: (cb: (diff: PauseReviewResult) => void) => {
      const listener = (_event: Electron.IpcRendererEvent, diff: PauseReviewResult): void => cb(diff)
      ipcRenderer.on('processControl:pause-review-ready', listener)
      return () => ipcRenderer.removeListener('processControl:pause-review-ready', listener)
    },
    onStatusChanged: (cb: (status: ProcessControlStatus) => void) => {
      const listener = (_event: Electron.IpcRendererEvent, status: ProcessControlStatus): void => cb(status)
      ipcRenderer.on('processControl:status-changed', listener)
      return () => ipcRenderer.removeListener('processControl:status-changed', listener)
    },
    onBlocked: (cb: (event: ProcessBlockedEvent) => void) => {
      const listener = (_event: Electron.IpcRendererEvent, blockedEvent: ProcessBlockedEvent): void =>
        cb(blockedEvent)
      ipcRenderer.on('processControl:blocked', listener)
      return () => ipcRenderer.removeListener('processControl:blocked', listener)
    }
  },
  usbControl: {
    getStatus: () => ipcRenderer.invoke('usbControl:get-status'),
    updateRules: (rules: UsbControlRules) => ipcRenderer.invoke('usbControl:update-rules', rules),
    onStatusChanged: (cb: (status: UsbControlStatus) => void) => {
      const listener = (_event: Electron.IpcRendererEvent, status: UsbControlStatus): void => cb(status)
      ipcRenderer.on('usbControl:status-changed', listener)
      return () => ipcRenderer.removeListener('usbControl:status-changed', listener)
    }
  },
  systemInfo: {
    getHardwareInfo: () => ipcRenderer.invoke('systemInfo:get-hardware-info'),
    getInstalledPrograms: () => ipcRenderer.invoke('systemInfo:get-installed-programs')
  },
  appSettings: {
    getDisplayName: () => ipcRenderer.invoke('appSettings:get-display-name'),
    setDisplayName: (name: string) => ipcRenderer.invoke('appSettings:set-display-name', name),
    onDisplayNameChanged: (cb: (name: string) => void) => {
      const listener = (_event: Electron.IpcRendererEvent, name: string): void => cb(name)
      ipcRenderer.on('appSettings:display-name-changed', listener)
      return () => ipcRenderer.removeListener('appSettings:display-name-changed', listener)
    }
  },
  endpointBridge: {
    getStatus: () => ipcRenderer.invoke('endpointBridge:get-status'),
    importApiKeyFile: (): Promise<ImportApiKeyFileResult> =>
      ipcRenderer.invoke('endpointBridge:import-api-key-file')
  },
  assetSync: {
    getSystemInfo: () => ipcRenderer.invoke('assetSync:get-system-info'),
    getOptions: () => ipcRenderer.invoke('assetSync:get-options'),
    getAsset: (serial: string) => ipcRenderer.invoke('assetSync:get-asset', serial),
    submit: (data: AssetSubmitData) => ipcRenderer.invoke('assetSync:submit', data)
  },
  windowsSetting: {
    openDeepLink: (target: WindowsSettingDeepLink) => ipcRenderer.invoke('windowsSetting:open-deep-link', target),
    openSystemLocale: () => ipcRenderer.invoke('windowsSetting:open-system-locale'),
    openLocalAccountPassword: () => ipcRenderer.invoke('windowsSetting:open-local-account-password'),
    openInputHotkeys: () => ipcRenderer.invoke('windowsSetting:open-input-hotkeys'),
    openRenamePc: () => ipcRenderer.invoke('windowsSetting:open-rename-pc'),
    openTimeZone: () => ipcRenderer.invoke('windowsSetting:open-time-zone'),
    isWingetAvailable: () => ipcRenderer.invoke('windowsSetting:is-winget-available'),
    runWingetUpgrade: () => ipcRenderer.invoke('windowsSetting:run-winget-upgrade'),
    onWingetOutput: (cb: (chunk: string) => void) => {
      const listener = (_event: Electron.IpcRendererEvent, chunk: string): void => cb(chunk)
      ipcRenderer.on('windowsSetting:winget-output', listener)
      return () => ipcRenderer.removeListener('windowsSetting:winget-output', listener)
    },
    onWingetDone: (cb: (result: WingetDoneResult) => void) => {
      const listener = (_event: Electron.IpcRendererEvent, result: WingetDoneResult): void => cb(result)
      ipcRenderer.on('windowsSetting:winget-done', listener)
      return () => ipcRenderer.removeListener('windowsSetting:winget-done', listener)
    },
    runSmartClean: () => ipcRenderer.invoke('windowsSetting:run-smart-clean')
  }
}

contextBridge.exposeInMainWorld('api', api)
