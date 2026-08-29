import type { MonitoringApi } from './monitoring'
import type { ProcessControlApi } from './processControl'
import type { UsbControlApi } from './usbControl'
import type { SystemInfoApi } from './systemInfo'
import type { AssetSyncApi } from './assetSync'
import type { WindowsSettingApi } from './windowsSetting'

export type LockStateValue = 'locked' | 'unlocked'

export interface LockStatus {
  hasPassword: boolean
  hasRecoveryCode: boolean
  state: LockStateValue
  pauseOptionId?: string
  unlockExpiresAt: number | null
  lockedOutUntil: number | null
}

export interface UnlockResult {
  ok: boolean
  error?: string
  status?: LockStatus
  lockedOutUntil?: number
}

export interface SetPasswordResult {
  ok: boolean
  error?: string
  lockedOutUntil?: number
  /** Only present on a successful setInitialPassword() - shown once, never retrievable again. */
  recoveryCode?: string
}

export interface RecoveryResetResult {
  ok: boolean
  error?: 'invalid_code' | 'locked_out' | 'too_short'
  lockedOutUntil?: number
  /** The freshly-rotated code to show once - the code just used to reset is now consumed. */
  newRecoveryCode?: string
}

export interface RecoveryCodeResult {
  ok: boolean
  error?: 'invalid_password' | 'locked_out' | 'too_short'
  lockedOutUntil?: number
  code?: string
}

export interface SaveRecoveryFileResult {
  ok: boolean
  path?: string
  canceled?: boolean
}

export interface ReadRecoveryFileResult {
  ok: boolean
  code?: string
  error?: string
}

export interface ExitConfirmResult {
  ok: boolean
  error?: 'invalid_password' | 'locked_out' | 'too_short'
  lockedOutUntil?: number
}

export interface LockApi {
  getStatus: () => Promise<LockStatus>
  setInitialPassword: (password: string) => Promise<SetPasswordResult>
  changePassword: (currentPassword: string, newPassword: string) => Promise<SetPasswordResult>
  /** Actually unlocks after the admin has acknowledged the recovery code shown right after
   * setInitialPassword()/resetPasswordWithRecoveryCode() - see LockScreen.tsx. */
  finishSetup: () => Promise<LockStatus>
  unlock: (password: string) => Promise<UnlockResult>
  lockNow: () => Promise<LockStatus>
  logout: () => Promise<LockStatus>
  onStatusChanged: (cb: (status: LockStatus) => void) => () => void
  /** Fires when the user tried to close/logout while Process Control is disabled (so Lock is a
   * no-op) and today's nag hasn't been shown/snoozed yet - see lockManager's processControlNag. */
  onProcessControlNagNeeded: (cb: () => void) => () => void
  acknowledgeProcessControlNag: (dontShowAgain: boolean) => Promise<void>
  /** "Forgot password" flow - verifies the one-time-use recovery code and, if valid, sets
   * newPassword and rotates in a fresh recovery code (returned once, must be shown again). */
  resetPasswordWithRecoveryCode: (code: string, newPassword: string) => Promise<RecoveryResetResult>
  /** Regenerates the recovery code without going through a lockout - requires knowing the
   * current password (e.g. the admin lost their saved copy). */
  regenerateRecoveryCode: (currentPassword: string) => Promise<RecoveryCodeResult>
  /** Prompts a native save dialog and writes the code to a safeStorage-encrypted file. */
  saveRecoveryCodeFile: (code: string) => Promise<SaveRecoveryFileResult>
  /** Prompts a native open dialog and decrypts a previously-saved recovery code file. */
  readRecoveryCodeFile: () => Promise<ReadRecoveryFileResult>
  /** Fires when the tray's "Quit" was clicked and a password has been set, so exiting the app
   * entirely (unlike minimizing to tray) needs to be confirmed with the admin password first. */
  onExitConfirmNeeded: (cb: () => void) => () => void
  confirmExit: (password: string) => Promise<ExitConfirmResult>
  /** ExitConfirmModal calls this when it closes *without* the app having actually quit (i.e. on
   * Cancel - a successful confirmExit() already exits the process, nothing to dismiss) - see
   * requestQuit()'s doc comment in src/main/index.ts. Restores the window to whatever visibility
   * it had before requestQuit() revealed it, mirroring dismissPauseConfirm()'s reasoning. */
  dismissExitConfirm: () => void
}

export interface SetDisplayNameResult {
  ok: boolean
  error?: 'empty' | 'too_long'
  displayName?: string
}

export interface AppSettingsApi {
  getDisplayName: () => Promise<string>
  setDisplayName: (name: string) => Promise<SetDisplayNameResult>
  /** Fires whenever the display name changes, from any source (this window's own Settings save,
   * or - since it's shared across the process - any other future caller) - see appSettings.ts's
   * onDisplayNameChanged doc comment. */
  onDisplayNameChanged: (cb: (name: string) => void) => () => void
}

export interface EndpointBridgeConfig {
  apiBaseUrl: string
  apiToken: string
}

// What the renderer is ever allowed to see -- never the real token, only whether one is already
// imported. The real value never round-trips out of the main process once saved (not just
// hidden by CSS/an input type) -- see endpointBridgeConfig.ts's own doc comment for why: this
// token is a real access-control credential, and "reveal on click" still leaves it sitting in
// the renderer's memory/DevTools regardless of whether an eye button was ever pressed. There is
// no manual URL/token entry form any more either -- see CLAUDE.md "Endpoint Smart Guard: single
// unified program" -> "Generate Api Key" -- the only way in is importing the .itkey file a
// Manager downloads from the web Settings page.
export interface EndpointBridgeConfigView {
  apiBaseUrl: string
  hasApiToken: boolean
}

export interface ImportApiKeyFileResult {
  ok: boolean
  canceled?: boolean
  error?: string
  config?: EndpointBridgeConfigView
}

export interface EndpointBridgeApi {
  getStatus: () => Promise<EndpointBridgeConfigView>
  /** Opens a native file picker for the .itkey file downloaded from the web Settings page's
   * "Generate Api Key" card, parses + validates it, and saves the result. This is the ONLY way
   * this app ever learns the server URL/token -- there is no manual entry form. */
  importApiKeyFile: () => Promise<ImportApiKeyFileResult>
}

export interface AppApi {
  openExternal: (url: string) => Promise<void>
  lock: LockApi
  monitoring: MonitoringApi
  processControl: ProcessControlApi
  usbControl: UsbControlApi
  systemInfo: SystemInfoApi
  appSettings: AppSettingsApi
  endpointBridge: EndpointBridgeApi
  assetSync: AssetSyncApi
  windowsSetting: WindowsSettingApi
}
