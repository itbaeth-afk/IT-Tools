// See CLAUDE.md "Endpoint Smart Guard: single unified program" -> "Phase 2 design - Windows
// Config, redesigned as deep-links". Items 1/2/4/5/6 just open the relevant native Windows
// Settings page via a ms-settings: URI (shell.openExternal) -- Windows owns its own elevation/
// restart UI for those, so this app has no registry/WMI-writing code left for them at all.
// Item 9 (Windows Update on/off) was dropped entirely, confirmed with the user, not ported.

// 'rename' / 'input-hotkey' / 'time-zone' were dropped from this union -- real on-machine testing
// (EnumWindows-based "did a new window actually appear" checks, not just "did the command error")
// found their ms-settings: pages each needed one extra manual click to reach the control that
// actually matters (About -> scroll to Rename this PC; Typing -> Advanced keyboard settings; Date
// & time -> Change time zone), while a classic Control Panel applet opens straight to it in one
// step. Delivery Optimization and display language have no such classic applet (pure Windows
// 10/11 features), so those two keep using shell.openExternal() here.
export type WindowsSettingDeepLink = 'delivery-optimization' | 'display-language'

export interface RustDeskUpdateInfo {
  installed: string
  latest: string
}

export interface WindowsSettingResult {
  ok: boolean
  error?: string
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
  /** Opens the classic "Text Services and Input Languages" dialog straight to its Advanced Key
   * Settings tab (control.exe input.dll,,{GUID}{HOTKEYS}) -- confirmed on a real machine to open
   * directly, unlike ms-settings:typing which lands on the general Typing page one click away. */
  openInputHotkeys: () => Promise<WindowsSettingResult>
  /** Opens System Properties straight to the Computer Name tab (SystemPropertiesComputerName.exe)
   * -- confirmed on a real machine to open directly, unlike ms-settings:about which lands on the
   * general About page with "Rename this PC" further down. */
  openRenamePc: () => Promise<WindowsSettingResult>
  /** Opens the classic Date and Time dialog (control.exe timedate.cpl), which has "Change time
   * zone..." right on its first tab -- confirmed on a real machine to open directly, unlike
   * ms-settings:dateandtime which lands on the general Date & time page. */
  openTimeZone: () => Promise<WindowsSettingResult>
  isWingetAvailable: () => Promise<boolean>
  /** Runs `winget upgrade --all` in a new elevated console -- Windows shows a UAC prompt first.
   * The caller must confirm first. */
  runWingetUpgrade: () => Promise<WindowsSettingResult>
  /** Spawns a new, visible console window running SmartCleanAI (Win11Debloat) -- the caller must
   * confirm with the admin first, this downloads and runs unpinned third-party code. */
  runSmartClean: () => Promise<WindowsSettingResult>
  /** Runs `winget uninstall` for "Windows Web Experience Pack" (Windows 11 Widgets) in a new
   * elevated console -- Windows shows a UAC prompt first. The caller must confirm first. */
  removeWebExperiencePack: () => Promise<WindowsSettingResult>
  /** Runs the bundled Update-RustDesk.ps1 in a new elevated console -- Windows shows a UAC prompt
   * first. The caller must confirm first. */
  updateRustDesk: () => Promise<WindowsSettingResult>
  /** A newer RustDesk the admin hasn't put off yet, or null. Asks GitHub at most once a day. */
  checkRustDeskUpdate: () => Promise<RustDeskUpdateInfo | null>
  /** "Later": stop offering this version (a newer one is offered again). */
  dismissRustDeskUpdate: (latest: string) => Promise<void>
}
