import { app, shell, BrowserWindow, Menu, Tray, ipcMain, nativeImage, dialog, safeStorage, powerMonitor } from 'electron'
import { join } from 'path'
import { readFileSync, writeFileSync } from 'fs'
import { LockManager } from './lock/lockManager'
import { AppSettingsService } from './appSettings'
import { MonitoringService } from './monitoring'
import { eventsToCsv, eventsToJson } from './monitoring/logExporter'
import { ProcessControlService } from './processControl/processControlService'
import { UsbControlService } from './usbControl/usbControlService'
import { getHardwareInfo, getInstalledPrograms } from './systemInfo/systemInfoService'
import { programsToCsv } from './systemInfo/programsExporter'
import { EndpointBridge } from './endpointBridge/endpointBridge'
import { EndpointBridgeConfigService } from './endpointBridge/endpointBridgeConfig'
import { AssetSyncClient } from './assetSync/assetSyncClient'
import { getAssetSystemInfoDiagnostic } from './assetSync/assetInfoService'
import { runDailyAssetSyncIfDue } from './assetSync/dailyAssetSync'
import { WindowsSettingService } from './windowsSetting/windowsSettingService'
import { RustDeskUpdateCheck } from './windowsSetting/rustDeskUpdateCheck'
import { rustDeskSetupDir } from './remoteSupport/remoteSupport'
import type { AssetSubmitData } from '@shared/assetSync'
import type { WindowsSettingDeepLink } from '@shared/windowsSetting'
import type { LockStatus } from '@shared/api'
import type { ExportLogsRequest, ExportLogsResult, RetentionSettings } from '@shared/monitoring'
import { PROCESS_CONTROL_PAUSE_OPTIONS, type ProcessControlRules } from '@shared/processControl'
import type { UsbControlRules } from '@shared/usbControl'

// The Windows uninstaller (installer/installer.iss) invokes this same exe with one of these
// flags to gate uninstallation - both behind the admin password and behind the app not still
// being open - before any of the normal single-instance / window bootstrap below runs. See
// CLAUDE.md's Windows installer section.
const checkFlagIndex = process.argv.indexOf('--check-uninstall-password-required')
const verifyFlagIndex = process.argv.indexOf('--verify-uninstall-password-file')
const checkRunningFlagIndex = process.argv.indexOf('--is-another-instance-running')
const quitRunningFlagIndex = process.argv.indexOf('--quit-running-instance-file')
const isUninstallCliInvocation = checkFlagIndex !== -1 || verifyFlagIndex !== -1 || checkRunningFlagIndex !== -1

// Sent to the already-running instance through requestSingleInstanceLock()'s additionalData,
// so the uninstaller's probes never pop the dashboard window open (a real report: the probe's
// 'second-instance' event showed the LockScreen mid-uninstall, the admin typed the password
// there, which only unlocked the app, and the uninstaller kept saying it was still running).
interface SecondInstanceData {
  uninstallProbe?: boolean
  quitForUninstall?: string
}

function readPasswordFile(filePath: string | undefined): string {
  try {
    return filePath ? readFileSync(filePath, 'utf-8').trim() : ''
  } catch {
    return ''
  }
}

// Windows passes this back on every login-triggered launch once setLoginItemSettings() (below)
// registers it with this exact arg - a custom flag (same convention as the uninstall-CLI flags
// above), not Electron's own wasOpenedAtLogin/wasOpenedAsHidden detection, since the latter has
// real platform-specific quirks and this app is Windows-only anyway. Used to start the window
// hidden in the tray on an auto-launch instead of popping up in the user's face at every login -
// see createWindow()'s ready-to-show handler.
const isAutoLaunch = process.argv.includes('--auto-launch')

if (checkRunningFlagIndex !== -1) {
  // Doesn't need app.whenReady() - requestSingleInstanceLock() works immediately. If another
  // instance already holds the lock, this call returns false (exit 0 = "yes, running"); if we
  // successfully grab it, no other instance exists (exit 1 = "not running") - the brief lock we
  // just took is released when this process exits a moment later either way.
  const probe: SecondInstanceData = { uninstallProbe: true }
  const gotLock = app.requestSingleInstanceLock(probe)
  app.exit(gotLock ? 1 : 0)
} else if (quitRunningFlagIndex !== -1) {
  // Asks the running instance to quit, the same way the tray's password-gated Quit does - the
  // running instance re-verifies the password itself, so this flag can't bypass the quit lock.
  // Exit 1 = nothing was running. The uninstaller then waits for the instance to actually exit.
  const request: SecondInstanceData = {
    quitForUninstall: readPasswordFile(process.argv[quitRunningFlagIndex + 1])
  }
  const gotLock = app.requestSingleInstanceLock(request)
  app.exit(gotLock ? 1 : 0)
} else if (isUninstallCliInvocation) {
  // `safeStorage` (which LockManager.load() uses to decrypt lock-state.bin) throws until the
  // app is ready - this used to construct LockManager and call app.exit() synchronously here,
  // before app.whenReady() ever fired, so decryption always failed and silently fell back to
  // "no password set" (defaultState()). The uninstaller then concluded a password was never
  // required and never prompted for one, regardless of whether one had actually been set - a
  // real bug hit on a real install, not just a theoretical one. app.exit() below still
  // terminates the process before the `else` branch's normal bootstrap ever runs.
  app.whenReady().then(() => {
    const lm = new LockManager()
    if (checkFlagIndex !== -1) {
      app.exit(lm.getStatus().hasPassword ? 0 : 1)
      return
    }
    const password = readPasswordFile(process.argv[verifyFlagIndex + 1])
    const ok = !lm.getStatus().hasPassword || lm.attemptVerifyPassword(password).ok
    app.exit(ok ? 0 : 1)
  })
} else {
  bootstrapApp()
}

function bootstrapApp(): void {
  const isDev = !app.isPackaged

// Idle-triggered auto-lock, independent of Process Control's state - user-confirmed default.
const IDLE_LOCK_TIMEOUT_SECONDS = 10 * 60

// Only one dashboard window may run at a time. Losing this lock means another
// instance already holds it, so this process must quit rather than open a second window.
const gotSingleInstanceLock = app.requestSingleInstanceLock()
if (!gotSingleInstanceLock) {
  app.quit()
} else {
  let mainWindow: BrowserWindow | null = null
  let tray: Tray | null = null
  let isQuitting = false
  let statusPollTimer: ReturnType<typeof setInterval> | null = null
  let idleLockTimer: ReturnType<typeof setInterval> | null = null
  // Set while waiting on the renderer to acknowledge the Process Control nag before actually
  // hiding to tray - a hidden window's popup would never be seen, so the hide is deferred (the
  // lock itself still arms immediately, unaffected by this).
  let pendingHideAfterNag = false
  // Set by requestPause() when it had to show/focus a hidden window purely to render
  // PauseConfirmModal - cleared (and the window re-hidden) once the modal pings back via
  // processControl:pause-dismissed, so a tray-triggered pause never leaves the LockScreen
  // sitting open demanding a second unlock the admin didn't ask for.
  let pendingPauseReopenedWindow = false
  // Same pattern as pendingPauseReopenedWindow, for requestQuit()/ExitConfirmModal - a real bug
  // hit during an uninstall: quitting from the tray while locked/hidden revealed the LockScreen
  // behind the exit-confirm modal, and entering the password there just unlocked the dashboard
  // (an unrelated action) instead of confirming the quit, leaving the app open and requiring the
  // admin to close it all over again.
  let pendingQuitReopenedWindow = false

  // Constructed inside app.whenReady() below, not here - safeStorage (which LockManager/
  // LogStore/MonitoringSettingsStore all use to decrypt their persisted state) throws/misbehaves
  // if called before the app is ready, exactly the bug already fixed for the uninstall CLI-flag
  // path above. Declaring eagerly here used to make every launch silently fail to decrypt
  // lock-state.bin and fall back to "no password set", so the admin was asked to set up a brand
  // new password on every single restart even though one had already been saved.
  let lockManager!: LockManager
  let appSettingsService!: AppSettingsService
  let monitoringService!: MonitoringService
  let processControlService!: ProcessControlService
  let usbControlService!: UsbControlService
  let endpointBridgeConfigService!: EndpointBridgeConfigService
  let endpointBridge!: EndpointBridge
  let assetSyncClient!: AssetSyncClient
  let windowsSettingService!: WindowsSettingService
  let rustDeskUpdateCheck!: RustDeskUpdateCheck

  app.on('second-instance', (_event, _argv, _cwd, additionalData) => {
    const data = (additionalData ?? {}) as SecondInstanceData
    if (data.uninstallProbe) return
    if (typeof data.quitForUninstall === 'string') {
      quitForUninstall(data.quitForUninstall)
      return
    }
    if (mainWindow) {
      if (mainWindow.isMinimized()) mainWindow.restore()
      mainWindow.show()
      mainWindow.focus()
    }
  })

  // The tray icon color reflects Process Control's protection state, not the dashboard's lock
  // state - green ("tray-unlocked.png") while it's actively blocking installs, red
  // ("tray-locked.png") while it's off, regardless of whether the dashboard window itself is
  // currently visible or hidden.
  function trayIconFor(processControlEnabled: boolean): Electron.NativeImage {
    const file = processControlEnabled ? 'tray-unlocked.png' : 'tray-locked.png'
    return nativeImage.createFromPath(join(__dirname, '../../build', file))
  }

  function refreshTray(status: LockStatus): void {
    if (!tray) return
    const isProtected = isProcessControlEnabled()
    const name = appSettingsService.getDisplayName()
    tray.setImage(trayIconFor(isProtected))
    tray.setToolTip(isProtected ? `${name} — Protected` : `${name} — Not Protected`)
    tray.setContextMenu(buildTrayMenu(status))
  }

  // Temporarily disables Process Control (not the dashboard lock) for a chosen duration, then
  // resumes it automatically and forces a logout as a checkpoint - see
  // processControlService.pause()/onPauseExpired(). Only meaningful while Process Control is
  // actually enabled (nothing to pause otherwise).
  const PAUSE_OPTION_LABELS: Record<string, string> = {
    '10m': 'Pause 10 minutes',
    '30m': 'Pause 30 minutes',
    '1h': 'Pause 1 hour',
    '4h': 'Pause 4 hours',
    restart: 'Pause until restart'
  }

  function buildTrayMenu(status: LockStatus): Menu {
    return Menu.buildFromTemplate([
      {
        label: 'Open Dashboard',
        click: () => {
          mainWindow?.show()
          mainWindow?.focus()
        }
      },
      { type: 'separator' },
      {
        label: 'Lock Now',
        enabled: status.state === 'unlocked',
        click: () => performCloseToTray()
      },
      {
        label: 'Logout',
        enabled: status.state === 'unlocked',
        click: () => performCloseToTray()
      },
      {
        // Also enabled while already paused - lets the admin pick a new/extended duration
        // without waiting for the current one to run out first (see processControlService.pause()).
        label: 'Pause Protection',
        enabled: isProcessControlEnabled() || isProcessControlPaused(),
        submenu: PROCESS_CONTROL_PAUSE_OPTIONS.map((option) => ({
          label: PAUSE_OPTION_LABELS[option.id] ?? option.id,
          click: () => requestPause(option.id)
        }))
      },
      {
        label: 'Resume Protection',
        enabled: isProcessControlPaused(),
        click: () => {
          void processControlService.resumeNow().then(() => broadcastStatus(lockManager.getStatus()))
        }
      },
      { type: 'separator' },
      {
        label: `Quit ${appSettingsService.getDisplayName()}`,
        click: () => requestQuit()
      }
    ])
  }

  function broadcastStatus(status: LockStatus): void {
    refreshTray(status)
    mainWindow?.webContents.send('lock:status-changed', status)
  }

  // Only gates the tray icon color / the "not protected" nag now - locking itself is no longer
  // conditioned on this (see performCloseToTray()). Reversed from an earlier design where lock
  // was masked away entirely while this was off; the admin asked for the password/lock screen to
  // always be reachable so it can actually be set up and relied on independent of this toggle.
  function isProcessControlEnabled(): boolean {
    return processControlService.getStatus().rules.enabled
  }

  // Mirrors the same check Topbar.tsx uses - true only while a genuine active pause (not a
  // manual disable()) is why Process Control is off right now.
  function isProcessControlPaused(): boolean {
    const rules = processControlService.getStatus().rules
    return !rules.enabled && (rules.pausedUntil !== null || rules.pausedBootTimeAtPause !== null)
  }

  function showProcessControlNagIfDue(): void {
    if (lockManager.shouldShowProcessControlNag()) {
      mainWindow?.webContents.send('lock:process-control-nag-needed')
    }
  }

  // The single action behind Lock Now, Logout, the window's own close button, and the idle-lock
  // timer below - arms the lock (unless a manual pause is active - see
  // handleWindowHiddenToTray()) unconditionally, regardless of Process Control's state, then
  // hides the dashboard to the tray. If Process Control is off and the nag hasn't been shown/
  // snoozed, the hide is deferred until the nag is acknowledged - hiding first would send the
  // reminder into an already-invisible window, where it'd sit unseen until the next reopen.
  function performCloseToTray(): void {
    lockManager.handleWindowHiddenToTray()
    // No password set yet means setup itself isn't done - nagging about a separate, unrelated
    // feature before that's even configured is premature noise, not a useful reminder.
    if (
      !isProcessControlEnabled() &&
      lockManager.getStatus().hasPassword &&
      lockManager.shouldShowProcessControlNag()
    ) {
      // Defer telling the renderer (which would swap to LockScreen) and hiding until the nag is
      // acknowledged, so the admin sees the reminder over the page they were on, not a flash of
      // LockScreen right before the window vanishes.
      pendingHideAfterNag = true
      showProcessControlNagIfDue()
      return
    }
    broadcastStatus(lockManager.getStatus())
    mainWindow?.hide()
  }

  // Quitting is the one way to stop Process Control's dashboard-side visibility entirely, and the
  // Windows Service used to keep enforcing rules regardless - which meant quitting could leave
  // an admin locked out of installing anything with no dashboard left to turn Process Control
  // back off. Deliberately not fixed by tying enforcement to the dashboard process being alive
  // instead (see processControlService.disable()'s callers) - that would let anyone bypass
  // protection for free via Task Manager's End Task, no password needed, defeating the entire
  // reason enforcement lives in a separate always-on service. Instead: quitting through this
  // *password-gated* flow now also disables Process Control as part of the same action, so the
  // admin never ends up with blocking left on and no dashboard open to turn it off - a plain
  // kill/crash of the dashboard still leaves enforcement untouched, exactly as intended.
  // Gated behind the same admin password as everything here - a standard user can minimize to
  // tray but can't make the app disappear outright without it. Skipped when no password has ever
  // been set, same fail-open-when-nothing-configured pattern as the uninstall password gate.
  //
  // Real user request: quitting via this tray action must stay quit until the admin deliberately
  // reopens it (double-clicking the icon/shortcut) - not silently come back on the next Windows
  // login. Without this, `openAtLogin: true` (set unconditionally on every real launch, see
  // app.whenReady() below) would leave the login-item registration in place even after an admin
  // explicitly asked to close the app completely, so it would just relaunch itself at the very
  // next login regardless of that choice. Only THIS confirmed-quit path clears it - a plain
  // minimize-to-tray (performCloseToTray()) or a crash/Task-Manager kill must not, since those
  // were never a deliberate "stop running" decision the same way typing the password here is.
  // `whenReady()`'s own `setLoginItemSettings({ openAtLogin: true, ... })` call re-registers it
  // unconditionally the next time the app actually starts (a manual double-click), so normal
  // auto-start-at-login behavior resumes from that point on with no extra step needed.
  function disableAutoLaunchOnQuit(): void {
    if (app.isPackaged) app.setLoginItemSettings({ openAtLogin: false })
  }

  // Same effect as a confirmed tray Quit (lock:confirm-exit), triggered by the uninstaller after
  // it has already asked for the admin password. A wrong password is ignored silently; the
  // uninstaller then falls back to asking the admin to quit from the tray.
  function quitForUninstall(password: string): void {
    if (!lockManager) return
    if (lockManager.getStatus().hasPassword && !lockManager.attemptVerifyPassword(password).ok) return
    processControlService.disable()
    disableAutoLaunchOnQuit()
    isQuitting = true
    app.quit()
  }

  function requestQuit(): void {
    if (!lockManager.getStatus().hasPassword) {
      processControlService.disable()
      disableAutoLaunchOnQuit()
      isQuitting = true
      app.quit()
      return
    }
    // Only show()/focus() to render ExitConfirmModal if the window wasn't already visible - see
    // pendingQuitReopenedWindow's comment. If it was hidden/locked, this reveals the LockScreen
    // underneath the modal; lock:exit-confirm-dismissed (fired only when the modal closes
    // *without* the app having quit - see ExitConfirmModal.tsx) hides it again.
    if (!mainWindow?.isVisible()) {
      pendingQuitReopenedWindow = true
    }
    mainWindow?.show()
    mainWindow?.focus()
    mainWindow?.webContents.send('lock:exit-confirm-needed')
  }

  // Pausing is a time-limited version of disable() (see processControlService.pause()), so it's
  // gated behind the same admin password - skipped only when no password has ever been set.
  function requestPause(pauseOptionId: string): void {
    if (!lockManager.getStatus().hasPassword) {
      processControlService.pause(pauseOptionId)
      broadcastStatus(lockManager.getStatus())
      return
    }
    // Only show()/focus() to render PauseConfirmModal if the window wasn't already visible - a
    // tray-triggered pause shouldn't otherwise open the dashboard. If it was hidden/locked, it'll
    // reveal the LockScreen underneath the modal; processControl:pause-dismissed (fired once the
    // modal closes, success or cancel) hides it again so that LockScreen is never left sitting
    // open demanding a second unlock the admin never asked for.
    if (!mainWindow?.isVisible()) {
      pendingPauseReopenedWindow = true
    }
    mainWindow?.show()
    mainWindow?.focus()
    mainWindow?.webContents.send('processControl:pause-confirm-needed', pauseOptionId)
  }

  function createWindow(): void {
    mainWindow = new BrowserWindow({
      width: 1280,
      height: 800,
      minWidth: 1024,
      minHeight: 700,
      show: false,
      autoHideMenuBar: true,
      icon: join(__dirname, '../../build/icon.ico'),
      backgroundColor: '#FADDE1',
      title: appSettingsService.getDisplayName(),
      webPreferences: {
        preload: join(__dirname, '../preload/index.js'),
        sandbox: false
      }
    })

    Menu.setApplicationMenu(null)

    // The window's title is fully controlled by appSettingsService (see the `title` option
    // above and the onDisplayNameChanged subscription below) - without this, Electron's default
    // behavior re-syncs the title to index.html's static <title> tag the instant the page
    // finishes loading, clobbering whatever the admin already set from Settings.
    mainWindow.on('page-title-updated', (event) => {
      event.preventDefault()
    })

    mainWindow.on('ready-to-show', () => {
      // An auto-launched instance (see isAutoLaunch above) stays hidden in the tray from the
      // very first frame - same end state as a manual close (performCloseToTray()), just without
      // that function's own side effects (Process Control nag, lock-state bookkeeping), which
      // assume a real "the user just closed this" moment, not "starting up already hidden."
      if (!isAutoLaunch) mainWindow?.show()
    })

    mainWindow.on('close', (event) => {
      if (isQuitting) return
      event.preventDefault()
      performCloseToTray()
    })

    mainWindow.webContents.setWindowOpenHandler((details) => {
      shell.openExternal(details.url)
      return { action: 'deny' }
    })

    if (isDev && process.env['ELECTRON_RENDERER_URL']) {
      mainWindow.loadURL(process.env['ELECTRON_RENDERER_URL'])
    } else {
      mainWindow.loadFile(join(__dirname, '../renderer/index.html'))
    }
  }

  function createTray(): void {
    tray = new Tray(trayIconFor(isProcessControlEnabled()))
    refreshTray(lockManager.getStatus())
    tray.on('click', () => {
      mainWindow?.show()
      mainWindow?.focus()
    })
  }

  function registerIpcHandlers(): void {
    ipcMain.handle('lock:get-status', () => lockManager.getStatus())
    ipcMain.handle('lock:set-initial-password', (_e, password: string) =>
      lockManager.setInitialPassword(password)
    )
    ipcMain.handle('lock:finish-setup', () => lockManager.finishSetup())
    ipcMain.handle('lock:change-password', (_e, currentPassword: string, newPassword: string) =>
      lockManager.changePassword(currentPassword, newPassword)
    )
    ipcMain.handle('lock:unlock', (_e, password: string) => lockManager.unlock(password))
    ipcMain.handle('lock:lock-now', () => {
      performCloseToTray()
      return lockManager.getStatus()
    })
    ipcMain.handle('lock:logout', () => {
      performCloseToTray()
      return lockManager.getStatus()
    })
    ipcMain.handle('lock:acknowledge-process-control-nag', (_e, dontShowAgain: boolean) => {
      if (dontShowAgain) lockManager.dismissProcessControlNag()
      if (pendingHideAfterNag) {
        pendingHideAfterNag = false
        broadcastStatus(lockManager.getStatus())
        mainWindow?.hide()
      }
    })
    ipcMain.handle('lock:confirm-exit', (_e, password: string) => {
      const check = lockManager.attemptVerifyPassword(password)
      if (!check.ok) {
        return { ok: false, error: check.error, lockedOutUntil: check.lockedOutUntil }
      }
      // See requestQuit()'s comment - the admin just proved they're the admin, so this is the
      // one place quitting is also allowed to turn Process Control off, rather than leaving it
      // enforcing with no dashboard left open to disable it.
      processControlService.disable()
      disableAutoLaunchOnQuit()
      isQuitting = true
      app.quit()
      return { ok: true }
    })
    ipcMain.handle('lock:reset-password-with-recovery-code', (_e, code: string, newPassword: string) => {
      const result = lockManager.resetPasswordWithRecoveryCode(code, newPassword)
      broadcastStatus(lockManager.getStatus())
      return result
    })
    ipcMain.handle('lock:regenerate-recovery-code', (_e, currentPassword: string) =>
      lockManager.regenerateRecoveryCode(currentPassword)
    )
    ipcMain.handle('lock:save-recovery-code-file', async (_e, code: string) => {
      const dialogOptions = {
        defaultPath: 'endpoint-smart-guard-recovery-code.esgrec',
        filters: [{ name: 'Recovery Code', extensions: ['esgrec'] }]
      }
      const result = mainWindow
        ? await dialog.showSaveDialog(mainWindow, dialogOptions)
        : await dialog.showSaveDialog(dialogOptions)
      if (result.canceled || !result.filePath) {
        return { ok: false, canceled: true }
      }
      try {
        const payload = safeStorage.isEncryptionAvailable()
          ? safeStorage.encryptString(code)
          : Buffer.from(code, 'utf-8')
        writeFileSync(result.filePath, payload)
        return { ok: true, path: result.filePath }
      } catch {
        return { ok: false, error: 'write_failed' }
      }
    })
    ipcMain.handle('lock:read-recovery-code-file', async () => {
      const dialogOptions = { filters: [{ name: 'Recovery Code', extensions: ['esgrec'] }], properties: ['openFile' as const] }
      const result = mainWindow
        ? await dialog.showOpenDialog(mainWindow, dialogOptions)
        : await dialog.showOpenDialog(dialogOptions)
      if (result.canceled || !result.filePaths[0]) {
        return { ok: false, error: 'canceled' }
      }
      try {
        const raw = readFileSync(result.filePaths[0])
        const code = safeStorage.isEncryptionAvailable() ? safeStorage.decryptString(raw) : raw.toString('utf-8')
        return { ok: true, code }
      } catch {
        return { ok: false, error: 'read_failed' }
      }
    })

    ipcMain.handle('monitoring:get-system-status', () => monitoringService.getSystemStatus())
    ipcMain.handle('monitoring:get-recent-events', (_e, limit?: number) =>
      monitoringService.getRecentEvents(limit)
    )
    ipcMain.handle('monitoring:get-app-usage-today', () => monitoringService.getAppUsageToday())
    ipcMain.handle('monitoring:get-retention-settings', () => monitoringService.getRetentionSettings())
    ipcMain.handle('monitoring:set-retention-settings', (_e, settings: RetentionSettings) =>
      monitoringService.setRetentionSettings(settings)
    )
    ipcMain.handle('monitoring:get-log-storage-info', () => monitoringService.getLogStorageInfo())
    ipcMain.handle('monitoring:clear-all-logs', (_e, password: string) => {
      if (lockManager.getStatus().hasPassword) {
        const check = lockManager.attemptVerifyPassword(password)
        if (!check.ok) {
          return { ok: false, error: check.error, lockedOutUntil: check.lockedOutUntil }
        }
      }
      monitoringService.clearAllLogs()
      return { ok: true }
    })
    ipcMain.handle('monitoring:get-events-in-range', (_e, startMs: number, endMs: number) =>
      monitoringService.getEventsInRange(startMs, endMs)
    )
    ipcMain.handle('monitoring:export-logs', async (_e, request: ExportLogsRequest): Promise<ExportLogsResult> => {
      const events = monitoringService
        .getEventsInRange(request.startMs, request.endMs)
        .filter((event) => request.categories.includes(event.type))
      const programs = request.includeInstalledPrograms ? await getInstalledPrograms() : null

      const defaultName = `endpoint-smart-guard-logs.${request.format}`
      const dialogOptions = {
        defaultPath: defaultName,
        filters:
          request.format === 'csv'
            ? [{ name: 'CSV', extensions: ['csv'] }]
            : [{ name: 'JSON', extensions: ['json'] }]
      }
      const result = mainWindow
        ? await dialog.showSaveDialog(mainWindow, dialogOptions)
        : await dialog.showSaveDialog(dialogOptions)
      if (result.canceled || !result.filePath) {
        return { ok: false, error: 'canceled' }
      }

      try {
        let content: string
        if (request.format === 'csv') {
          content = eventsToCsv(events)
          if (programs) {
            content += `\n\n## Installed Programs\n${programsToCsv(programs)}`
          }
        } else {
          content = programs
            ? JSON.stringify({ logs: events, installedPrograms: programs }, null, 2)
            : eventsToJson(events)
        }
        writeFileSync(result.filePath, content, 'utf-8')
        return { ok: true, path: result.filePath }
      } catch {
        return { ok: false, error: 'write_failed' }
      }
    })

    ipcMain.handle('processControl:get-status', () => processControlService.getStatus())
    ipcMain.handle('processControl:enable', async () => {
      // Report the "protection just turned on" event with an empty diff (see CLAUDE.md "Endpoint
      // Control" Phase 3 requirement 3) only when this genuinely transitions from disabled ->
      // enabled here -- resumeNow()/resumeFromPause() (a different IPC call) flip the same
      // rules.enabled flag but already report their own real diff via onPauseReviewReady below,
      // so checking the state right before calling enable() (not a generic status-changed
      // listener) is what keeps those two reports from overlapping on the same transition.
      const wasEnabled = processControlService.getStatus().rules.enabled
      const status = await processControlService.enable()
      if (!wasEnabled) endpointBridge.reportInstallActivity([], [])
      return status
    })
    // Turning off the one thing actually enforcing endpoint protection needs the admin password -
    // skipped only if no password has ever been set (same fail-open pattern as clearAllLogs/the
    // uninstall gate).
    ipcMain.handle('processControl:disable', (_e, password: string) => {
      if (lockManager.getStatus().hasPassword) {
        const check = lockManager.attemptVerifyPassword(password)
        if (!check.ok) {
          return { ok: false, error: check.error, lockedOutUntil: check.lockedOutUntil }
        }
      }
      return { ok: true, status: processControlService.disable() }
    })
    // Same password requirement as disable() - pausing is just a time-limited version of it.
    ipcMain.handle('processControl:pause', (_e, pauseOptionId: string, password: string) => {
      if (lockManager.getStatus().hasPassword) {
        const check = lockManager.attemptVerifyPassword(password)
        if (!check.ok) {
          return { ok: false, error: check.error, lockedOutUntil: check.lockedOutUntil }
        }
      }
      return { ok: true, status: processControlService.pause(pauseOptionId) }
    })
    ipcMain.handle('processControl:resume-now', () => processControlService.resumeNow())
    // Topbar's padlock - see AppApi's reaffirmProtection doc comment. No password: this only
    // ever increases protection (end a pause, or just re-scan installed apps), same tier as
    // enable()/resumeNow().
    ipcMain.handle('processControl:reaffirm-protection', () => processControlService.reaffirmProtection())
    ipcMain.handle('processControl:get-approved-applications', () => processControlService.getApprovedApplications())
    // ProcessControlPage's "Rescan now" button - re-scans installed applications regardless of
    // enabled/paused state (unlike reaffirmProtection, this never touches enabled/pausedUntil).
    ipcMain.handle('processControl:refresh-approved-applications', async () => {
      await processControlService.refreshApprovedApplications()
      return processControlService.getStatus()
    })
    ipcMain.handle('processControl:get-snapshot-history', () => processControlService.getSnapshotHistory())
    ipcMain.handle('processControl:get-components-for-application', (_e, applicationId: string) =>
      processControlService.getComponentsForApplication(applicationId)
    )
    ipcMain.handle('processControl:get-pending-components', () => processControlService.getPendingComponents())
    // No password: same tier as editing allowedApplications - "trust this file", not "turn off
    // enforcement" (see ApplicationComponent's doc comment).
    ipcMain.handle('processControl:approve-modified-component', (_e, componentId: string) =>
      processControlService.approveModifiedComponent(componentId)
    )
    ipcMain.handle('processControl:approve-modified-components', (_e, componentIds: string[]) =>
      processControlService.approveModifiedComponents(componentIds)
    )
    ipcMain.handle('processControl:start-learning-mode', (_e, exePath: string) =>
      processControlService.startLearningMode(exePath)
    )
    ipcMain.handle('processControl:stop-learning-mode', () => processControlService.stopLearningMode())
    ipcMain.handle('processControl:approve-learned-components', (_e, paths: string[]) =>
      processControlService.approveLearnedComponents(paths)
    )
    // See requestPause()'s comment above and AppApi's dismissPauseConfirm doc comment - restores
    // the window to whatever visibility it had before a tray-triggered pause needed it shown.
    ipcMain.on('processControl:pause-dismissed', () => {
      if (pendingPauseReopenedWindow) {
        pendingPauseReopenedWindow = false
        mainWindow?.hide()
      }
    })
    ipcMain.on('lock:exit-confirm-dismissed', () => {
      if (pendingQuitReopenedWindow) {
        pendingQuitReopenedWindow = false
        mainWindow?.hide()
      }
    })
    ipcMain.handle('processControl:update-rules', (_e, rules: ProcessControlRules) =>
      processControlService.updateRules(rules)
    )
    ipcMain.handle('processControl:allow-and-relaunch', (_e, blockedEventId: string, password: string) =>
      processControlService.allowAndRelaunch(blockedEventId, password)
    )
    // BlockedNotificationBanner's "Add" button - see AppApi's addAllowedApplication doc comment.
    ipcMain.handle('processControl:add-allowed-application', (_e, path: string | null) =>
      processControlService.addAllowedApplication(path)
    )
    ipcMain.handle('processControl:add-allowed-applications', (_e, paths: Array<string | null>) =>
      processControlService.addAllowedApplications(paths)
    )
    // Lets the rule editor add an AllowedApplication entry by browsing to the exe instead of
    // typing the path by hand - the page itself is only reachable once unlocked, same as editing
    // trustedFolders/blockedFilenames there, so no separate password check is needed here.
    ipcMain.handle('processControl:pick-executable', async () => {
      const dialogOptions = {
        filters: [{ name: 'Programs', extensions: ['exe', 'msi'] }],
        properties: ['openFile' as const]
      }
      const result = mainWindow
        ? await dialog.showOpenDialog(mainWindow, dialogOptions)
        : await dialog.showOpenDialog(dialogOptions)
      if (result.canceled || !result.filePaths[0]) return null
      return result.filePaths[0]
    })
    // Dialog/file-IO lives here (same split as pick-executable above) - the actual export data
    // shape comes from processControlService.buildCatalogExport(), see its doc comment.
    ipcMain.handle('processControl:export-approved-catalog', async () => {
      const dialogOptions = {
        defaultPath: 'endpoint-smart-guard-approved-catalog.json',
        filters: [{ name: 'JSON', extensions: ['json'] }]
      }
      const result = mainWindow
        ? await dialog.showSaveDialog(mainWindow, dialogOptions)
        : await dialog.showSaveDialog(dialogOptions)
      if (result.canceled || !result.filePath) return false
      const payload = { version: 1, exportedAt: Date.now(), ...processControlService.buildCatalogExport() }
      writeFileSync(result.filePath, JSON.stringify(payload, null, 2), 'utf-8')
      return true
    })
    ipcMain.handle('processControl:import-approved-catalog', async () => {
      const dialogOptions = { filters: [{ name: 'JSON', extensions: ['json'] }], properties: ['openFile' as const] }
      const result = mainWindow
        ? await dialog.showOpenDialog(mainWindow, dialogOptions)
        : await dialog.showOpenDialog(dialogOptions)
      if (result.canceled || !result.filePaths[0]) return processControlService.getStatus()
      try {
        const parsed = JSON.parse(readFileSync(result.filePaths[0], 'utf-8'))
        return processControlService.applyCatalogImport(parsed)
      } catch {
        // Not valid JSON in the expected shape - leave rules untouched rather than guessing.
        return processControlService.getStatus()
      }
    })

    ipcMain.handle('processControl:exclude-approved-application', (_e, name: string, publisher: string | null) =>
      processControlService.excludeApprovedApplication(name, publisher)
    )
    ipcMain.handle('processControl:include-approved-application', (_e, name: string, publisher: string | null) =>
      processControlService.includeApprovedApplication(name, publisher)
    )

    ipcMain.handle('usbControl:get-status', () => usbControlService.getStatus())
    ipcMain.handle('usbControl:update-rules', (_e, rules: UsbControlRules) =>
      usbControlService.updateRules(rules)
    )

    ipcMain.handle('systemInfo:get-hardware-info', () => getHardwareInfo())
    ipcMain.handle('systemInfo:get-installed-programs', () => getInstalledPrograms())

    ipcMain.handle('appSettings:get-display-name', () => appSettingsService.getDisplayName())
    ipcMain.handle('appSettings:set-display-name', (_e, name: string) => appSettingsService.setDisplayName(name))

    ipcMain.handle('endpointBridge:get-status', () => endpointBridgeConfigService.getView())
    // The ONLY way this app ever learns the server URL/token -- see CLAUDE.md "Endpoint Smart
    // Guard: single unified program" -> "Generate Api Key". No manual entry form exists.
    ipcMain.handle('endpointBridge:import-api-key-file', async () => {
      const dialogOptions = {
        filters: [{ name: 'Api Key', extensions: ['itkey'] }],
        properties: ['openFile' as const]
      }
      const result = mainWindow
        ? await dialog.showOpenDialog(mainWindow, dialogOptions)
        : await dialog.showOpenDialog(dialogOptions)
      if (result.canceled || !result.filePaths[0]) {
        return { ok: false, canceled: true }
      }
      try {
        const raw = readFileSync(result.filePaths[0], 'utf-8').trim()
        const decoded = Buffer.from(raw, 'base64').toString('utf-8')
        const parsed = JSON.parse(decoded)
        if (
          typeof parsed.serverUrl !== 'string' || !parsed.serverUrl ||
          typeof parsed.token !== 'string' || !parsed.token
        ) {
          return { ok: false, error: 'invalid_file' }
        }
        const config = endpointBridgeConfigService.setFromKeyFile({
          apiBaseUrl: parsed.serverUrl,
          apiToken: parsed.token
        })
        return { ok: true, config }
      } catch {
        return { ok: false, error: 'invalid_file' }
      }
    })

    ipcMain.handle('assetSync:get-system-info', () => getAssetSystemInfoDiagnostic())
    ipcMain.handle('assetSync:get-options', () => assetSyncClient.getOptions())
    ipcMain.handle('assetSync:get-asset', (_e, serial: string) => assetSyncClient.getAsset(serial))
    ipcMain.handle('assetSync:submit', (_e, data: AssetSubmitData) => assetSyncClient.submit(data))

    ipcMain.handle('windowsSetting:open-deep-link', (_e, target: WindowsSettingDeepLink) =>
      windowsSettingService.openDeepLink(target)
    )
    ipcMain.handle('windowsSetting:open-system-locale', () => windowsSettingService.openSystemLocale())
    ipcMain.handle('windowsSetting:open-local-account-password', () =>
      windowsSettingService.openLocalAccountPassword()
    )
    ipcMain.handle('windowsSetting:open-input-hotkeys', () => windowsSettingService.openInputHotkeys())
    ipcMain.handle('windowsSetting:open-rename-pc', () => windowsSettingService.openRenamePc())
    ipcMain.handle('windowsSetting:open-time-zone', () => windowsSettingService.openTimeZone())
    ipcMain.handle('windowsSetting:is-winget-available', () => windowsSettingService.isWingetAvailable())
    ipcMain.handle('windowsSetting:run-winget-upgrade', () => windowsSettingService.runWingetUpgrade())
    ipcMain.handle('windowsSetting:run-smart-clean', () => windowsSettingService.runSmartClean())
    ipcMain.handle('windowsSetting:remove-web-experience-pack', () =>
      windowsSettingService.removeWebExperiencePack()
    )
    ipcMain.handle('windowsSetting:update-rustdesk', () => windowsSettingService.updateRustDesk())
    ipcMain.handle('windowsSetting:check-rustdesk-update', () => rustDeskUpdateCheck.check())
    ipcMain.handle('windowsSetting:dismiss-rustdesk-update', (_event, latest: unknown) => {
      if (typeof latest === 'string' && latest.length <= 32) rustDeskUpdateCheck.dismiss(latest)
    })
  }

  app.whenReady().then(() => {
    // Registered on every real launch (cheap, idempotent - Electron/Windows no-ops if the value
    // is already set) so the app is always running by the next login regardless of whether
    // anyone manually reopens it - this is what makes the daily asset auto-sync (see
    // dailyAssetSync.ts) and continuous Process Control/USB Control enforcement actually reliable
    // across a reboot, not just "runs until the machine restarts and nobody remembers to reopen
    // it." `args` carries the flag isAutoLaunch checks above, so this specific launch knows to
    // stay hidden in the tray instead of showing the window - see createWindow().
    // Packaged builds only: in dev, process.execPath is node_modules\electron\dist\electron.exe,
    // so this would register a Startup entry that launches bare Electron (its default welcome
    // window) at every login, with no app path attached.
    if (app.isPackaged) {
      app.setLoginItemSettings({ openAtLogin: true, args: ['--auto-launch'] })
    }

    lockManager = new LockManager()
    appSettingsService = new AppSettingsService()
    monitoringService = new MonitoringService()
    processControlService = new ProcessControlService(lockManager)
    usbControlService = new UsbControlService()
    endpointBridgeConfigService = new EndpointBridgeConfigService()
    endpointBridge = new EndpointBridge(
      endpointBridgeConfigService,
      monitoringService,
      () => processControlService.getStatus().rules.enabled
    )
    // Shares the same apiBaseUrl/apiToken as endpointBridge above -- one "Central server" setting
    // covers both the websocket connection and the asset-sync HTTP calls, since they're the same
    // backend and the same shared static token either way (see CLAUDE.md "Endpoint Smart Guard:
    // single unified program").
    assetSyncClient = new AssetSyncClient(endpointBridgeConfigService)
    // Silent, best-effort daily re-sync for an already-registered machine -- see CLAUDE.md
    // "Endpoint Smart Guard: single unified program". Checked once per app start (never a
    // background interval of its own); no-ops instantly if it's not actually due yet, if the
    // Central server isn't configured, or if this machine has no owner on file yet.
    runDailyAssetSyncIfDue(assetSyncClient).catch(() => {})
    // extraResources (see electron-builder.yml) places the bundled Win11Debloat.ps1 outside the
    // asar, directly under resources/win11debloat -- it has to be a real file on disk, not inside
    // app.asar, since powershell.exe (an external process) reading `-File <path>` has no notion
    // of Electron's asar virtual filesystem. Only assembled at packaging time, so dev mode falls
    // back to the project's own resources/ folder instead (same files, checked into git).
    const smartCleanScriptPath = isDev
      ? join(app.getAppPath(), 'resources', 'win11debloat', 'Win11Debloat.ps1')
      : join(process.resourcesPath, 'win11debloat', 'Win11Debloat.ps1')
    const rustDeskUpdateScriptPath = isDev
      ? join(app.getAppPath(), 'resources', 'rustdesk', 'Update-RustDesk.ps1')
      : join(process.resourcesPath, 'rustdesk', 'Update-RustDesk.ps1')
    rustDeskUpdateCheck = new RustDeskUpdateCheck(join(app.getPath('userData'), 'rustdesk-update-check.json'))
    windowsSettingService = new WindowsSettingService(
      smartCleanScriptPath,
      rustDeskUpdateScriptPath,
      rustDeskSetupDir(app.getPath('exe'))
    )

    registerIpcHandlers()
    createWindow()
    createTray()

    // Applies live to the title bar/tray without a restart - the sidebar/topbar's own copy
    // updates independently via the appSettings:display-name-changed push event below.
    appSettingsService.onDisplayNameChanged((name) => {
      mainWindow?.setTitle(name)
      broadcastStatus(lockManager.getStatus())
      mainWindow?.webContents.send('appSettings:display-name-changed', name)
    })

    // Monitoring runs continuously regardless of lock state - only viewing the
    // collected data in the dashboard UI is gated behind the lock screen.
    monitoringService.start()
    monitoringService.onEvent((event) => {
      mainWindow?.webContents.send('monitoring:event', event)
    })

    // Process Control's poll loop always runs (cheap file checks) so status stays
    // accurate; the elevated watcher itself only spawns when the admin enables it.
    processControlService.start()
    processControlService.onStatusChanged((status) => {
      mainWindow?.webContents.send('processControl:status-changed', status)
      // The tray icon's color tracks this toggle - refresh it immediately instead of waiting
      // for the next 15s poll (see refreshTray()/trayIconFor()).
      broadcastStatus(lockManager.getStatus())
      // Read-only visibility for a Manager, not remote control - see CLAUDE.md "Endpoint
      // Control" per-device enforcement status. A no-op if the bridge isn't configured/connected.
      endpointBridge.reportEnforcementStatus(status.rules.enabled)
    })
    processControlService.onBlocked((event) => {
      mainWindow?.webContents.send('processControl:blocked', event)
    })
    processControlService.onLogEvent((event) => {
      mainWindow?.webContents.send('monitoring:event', event)
    })
    processControlService.onPauseReviewReady((diff) => {
      mainWindow?.webContents.send('processControl:pause-review-ready', diff)
      endpointBridge.reportInstallActivity(diff.added, diff.removed)
    })
    processControlService.onLearningSessionUpdate((status) => {
      mainWindow?.webContents.send('processControl:learning-session-update', status)
    })
    // A pause just resumed protection on its own (timer elapsed, or a real reboot was detected
    // for "until restart") - force a logout as a checkpoint since the admin may not be watching.
    processControlService.onPauseExpired(() => performCloseToTray())

    usbControlService.start()
    usbControlService.onStatusChanged((status) => {
      mainWindow?.webContents.send('usbControl:status-changed', status)
    })

    // Runs regardless of lock state, same as monitoring/process control above -- it's a no-op
    // until an admin configures a server URL from Settings (see EndpointBridgeConfigService).
    endpointBridge.start()

    lockManager.onStatusChanged(() => broadcastStatus(lockManager.getStatus()))

    // Catches a timed pause expiring (or a detected clock rollback) even while idle.
    statusPollTimer = setInterval(() => {
      broadcastStatus(lockManager.getStatus())
    }, 15_000)

    // Auto-lock after IDLE_LOCK_TIMEOUT_MS of no keyboard/mouse input, regardless of Process
    // Control's state (see performCloseToTray()) - only fires while the window is actually
    // visible, so it doesn't repeatedly re-trigger once already hidden/locked.
    idleLockTimer = setInterval(() => {
      if (mainWindow?.isVisible() && powerMonitor.getSystemIdleTime() >= IDLE_LOCK_TIMEOUT_SECONDS) {
        performCloseToTray()
      }
    }, 30_000)

    app.on('activate', () => {
      if (BrowserWindow.getAllWindows().length === 0) createWindow()
      else mainWindow?.show()
    })
  })

  app.on('before-quit', () => {
    isQuitting = true
    if (statusPollTimer) clearInterval(statusPollTimer)
    if (idleLockTimer) clearInterval(idleLockTimer)
    monitoringService.stop()
    processControlService.stop()
    usbControlService.stop()
    endpointBridge.stop()
  })

  app.on('window-all-closed', () => {
    // Windows/Linux: the app lives in the tray, so a hidden window should not quit it.
  })
  }
}
