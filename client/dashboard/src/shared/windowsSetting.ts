// See CLAUDE.md "Endpoint Smart Guard: single unified program" -> "Phase 2 design - Windows
// Config, redesigned as deep-links". Items 1/2/4/5/6 just open the relevant native Windows
// Settings page via a ms-settings: URI (shell.openExternal) -- Windows owns its own elevation/
// restart UI for those, so this app has no registry/WMI-writing code left for them at all.
// Item 9 (Windows Update on/off) was dropped entirely, confirmed with the user, not ported.

export type WindowsSettingDeepLink =
  | 'rename'
  | 'delivery-optimization'
  | 'display-language'
  | 'input-hotkey'
  | 'time-zone'

export interface WindowsSettingResult {
  ok: boolean
  error?: string
}

export interface WingetDoneResult {
  code: number | null
}

export interface WindowsSettingApi {
  /** Opens the given ms-settings: URI via shell.openExternal() -- no admin/elevation code here,
   * Windows' own Settings app owns its own UAC prompts and restart messaging. */
  openDeepLink: (target: WindowsSettingDeepLink) => Promise<WindowsSettingResult>
  /** Opens the legacy Region dialog (intl.cpl) -- not a ms-settings: URI, no direct deep link
   * exists to the "Change system locale" sub-dialog; the admin clicks through once there. */
  openSystemLocale: () => Promise<WindowsSettingResult>
  /** Opens netplwiz.exe -- lists every local account (not just the current user), matching this
   * feature's original requirement to target any account on a shared machine. */
  openLocalAccountPassword: () => Promise<WindowsSettingResult>
  isWingetAvailable: () => Promise<boolean>
  runWingetUpgrade: () => Promise<WindowsSettingResult>
  onWingetOutput: (cb: (chunk: string) => void) => () => void
  onWingetDone: (cb: (result: WingetDoneResult) => void) => () => void
  /** Spawns a new, visible console window running SmartCleanAI (Win11Debloat) -- the caller must
   * confirm with the admin first, this downloads and runs unpinned third-party code. */
  runSmartClean: () => Promise<WindowsSettingResult>
}
