import type { InstalledProgram } from './systemInfo'

export interface ProcessBlockedEvent {
  id: string
  type: 'process-blocked'
  processName: string
  path: string | null
  commandLine: string | null
  reason: string
  timestamp: number
}

/** A single admin-added application, allowed by exact file path or by its install folder
 * (prefix match, same matching rule as trustedFolders) - unconditionally trusted regardless of
 * baselineAt (see ProcessControlRules). This is a deliberately-kept manual escape hatch for
 * whatever the automatic baselineAt timestamp check can't handle well - most notably an
 * already-installed app that updates itself in place (its binary gets a fresh creation
 * timestamp on every update, which the baseline check alone would treat as "just installed" and
 * block). Added by hand via the rule editor's file browser. */
export interface AllowedApplication {
  id: string
  label: string
  path: string
  addedAt: number
}

/** One application the dashboard found already installed via the Windows uninstall registry
 * (see systemInfo.ts's getInstalledPrograms(), the same registry keys Control Panel's "Programs
 * and Features" reads) the last time it took a snapshot - see ProcessControlRules.approvedApplications.
 * Persisted richly in SQLite (dashboard/src/main/processControl/applicationDb.ts); this flat
 * shape is what gets mirrored into rules.json for Worker.cs to check installLocation against. */
export interface ApprovedApplication {
  id: string
  name: string
  version: string | null
  publisher: string | null
  installLocation: string | null
  source: 'registry'
  discoveredAt: number
  /** 'approved' has a usable installLocation and is enforced; 'pending-review' is a registry
   * entry with no InstallLocation/UninstallString-derived folder - surfaced in the UI (doc
   * section 6: "do not silently discard") but grants no trust on its own. */
  status: 'approved' | 'pending-review'
  /** True when discoverExecutables() hit its depth/count cap for this app's install folder -
   * component-level tracking (ApplicationComponent) is incomplete for it, so only folder-level
   * trust applies; surfaced in the UI rather than silently dropping the excess files. */
  componentsTruncated: boolean
  /** True when (name, publisher) matches an entry imported via importApprovedCatalog() - see
   * ApprovedCatalogEntry. Purely informational by itself (doesn't grant trust) - computed fresh
   * on every read, not persisted. The actual auto-heal-after-one-block behavior this enables
   * lives in processControlService.ts's pollEvents(), and additionally requires the live blocked
   * exe's own Authenticode signer to match this application's publisher - matching on name alone
   * would be spoofable (nothing stops unrelated software choosing the same display name). */
  inCatalog: boolean
  /** True when (name, publisher) matches an entry in rules.excludedApprovedApplications - the
   * admin explicitly decided not to trust this application even though Windows reports it
   * installed. computeApprovedApplicationsMirror() (processControlService.ts) is what actually
   * keeps an excluded entry out of what's mirrored to Worker.cs for enforcement; this field is
   * just for the UI's remove/restore toggle. A rescan finding this same application again does
   * NOT clear the exclusion - it's a deliberate admin decision, not a stale snapshot artifact. */
  excluded: boolean
}

/** One (name, publisher) pair from a previously-exported Application Snapshot on another machine
 * - see exportApprovedCatalog()/importApprovedCatalog(). Deliberately excludes installLocation
 * (meaningless across machines/usernames, unlike AllowedApplication's path) - this is a portable
 * "I've already vetted software with this identity" list, not itself a trust grant. A match only
 * ever short-circuits a *future* block once Windows' own registry independently confirms the same
 * (name, publisher) is actually installed on this machine too (see ApprovedApplication.inCatalog),
 * and even then only after the live blocked file's own Authenticode signer is verified against
 * publisher - see processControlService.ts's pollEvents(). */
export interface ApprovedCatalogEntry {
  name: string
  publisher: string | null
}

/** One row per Application Snapshot taken (enable()/resumeNow()/resumeFromPause()) - purely for
 * the "Snapshot History" display, see applicationDb.ts. */
export interface SnapshotRecord {
  id: number
  takenAt: number
  applicationCount: number
}

/** One discovered .exe belonging to an ApprovedApplication's install folder - the file-identity
 * layer that closes the gap Phase 1 disclosed: folder-level trust alone lets an approved app's
 * exe be silently swapped for something else at the same path. Persisted richly in SQLite
 * (applicationDb.ts); Worker.cs only ever needs the flat ApprovedComponent shape below. */
export interface ApplicationComponent {
  id: string
  applicationId: string
  filePath: string
  sizeBytes: number
  mtimeTicks: number
  sha256: string
  signatureStatus: 'valid' | 'not-signed' | 'invalid' | 'unknown'
  signerName: string | null
  fileVersion: string | null
  productName: string | null
  discoveredAt: number
  /** 'approved' is enforced (Worker.cs blocks anything at this path whose size/mtime don't match).
   * 'pending-review' means the file at this path changed since it was last approved and the new
   * file's signature didn't match well enough to auto-approve (see the update-policy reasoning in
   * processControlService.ts's refreshApprovedApplications()) - Worker.cs keeps enforcing the
   * *previous* fingerprint (the fields above stay at their last-approved values) until
   * approveModifiedComponent() is called. */
  status: 'approved' | 'pending-review'
  /** Only set while status is 'pending-review' - the *candidate* replacement's signer, so the UI
   * can show e.g. "signer changed from Acme Inc to unsigned" for the admin's approve decision. */
  pendingSignerName: string | null
  pendingSignatureStatus: ApplicationComponent['signatureStatus'] | null
}

/** The flat shape mirrored into rules.json for Worker.cs - deliberately excludes sha256/signature/
 * version metadata, which Worker.cs never needs (it only ever compares live size+mtime against
 * what was recorded, see Evaluate()'s component-modified check). */
export interface ApprovedComponent {
  path: string
  sizeBytes: number
  mtimeTicks: number
}

/** A Learning Mode session in progress - see learningMode.ts. Polling-based (unprivileged
 * Win32_Process queries), not the elevated Win32_ProcessStartTrace Worker.cs uses, since this is
 * an admin-attended, temporary discovery session, not always-on enforcement. */
export interface LearningSessionStatus {
  active: boolean
  targetExePath: string | null
  startedAt: number | null
  /** Deduplicated executable paths observed so far in the target's process lineage. */
  discoveredPaths: string[]
}

export interface ProcessControlRules {
  enabled: boolean
  blockedExtensions: string[]
  /** Default-deny model: an .exe/.msi is blocked unless its path starts with one of these
   * (unconditionally) - kept intentionally coarse, only genuinely Windows/vendor-owned system
   * folders belong here. */
  trustedFolders: string[]
  /** Manually-approved individual applications, exempt from the default-deny check the same way
   * trustedFolders is - see AllowedApplication. */
  allowedApplications: AllowedApplication[]
  /** Applications found already installed via the Windows uninstall registry as of the last
   * snapshot - this, not a timestamp, is what "already installed before protection was turned
   * on" means. See ApprovedApplication and Worker.cs's Evaluate(). Refreshed by
   * refreshApprovedApplications(), called from enable()/resumeNow()/resumeFromPause(). */
  approvedApplications: ApprovedApplication[]
  /** Per-file fingerprints for the executables discovered inside approved applications' install
   * folders (see ApplicationComponent) - lets Worker.cs additionally block a file whose size/mtime
   * changed since it was approved, even though its containing folder is still trusted. Empty for
   * applications where discovery hasn't run yet or was capped (see ApprovedApplication.componentsTruncated) -
   * folder-level trust alone still applies in that case, unchanged from Phase 1. */
  approvedComponents: ApprovedComponent[]
  /** Imported via importApprovedCatalog() - see ApprovedCatalogEntry. Never mirrored to Worker.cs
   * (it's not a path-based trust source Evaluate() could use) - only ever consulted dashboard-side,
   * in refreshApprovedApplications() (for the inCatalog display flag) and pollEvents() (for the
   * actual auto-heal-after-one-block check). */
  approvedCatalog: ApprovedCatalogEntry[]
  /** (name, publisher) pairs the admin explicitly removed from trust via the "โปรแกรมที่ได้รับ
   * อนุมัติ" panel's remove button, even though Windows' uninstall registry reports them
   * installed - see ApprovedApplication.excluded. Survives rescans (refreshApprovedApplications()
   * re-derives rules.approvedApplications through this list every time, see
   * computeApprovedApplicationsMirror()) until explicitly restored via includeApprovedApplication(). */
  excludedApprovedApplications: ApprovedCatalogEntry[]
  blockedFilenames: string[]
  commandPatterns: string[]
  temporaryAllowlist: { path: string; expiresAt: number }[]
  /** Epoch ms of the last Application Snapshot (see approvedApplications) - display-only now
   * ("baselineLabel" in the UI). No longer consulted for any allow/block decision - an
   * executable is never trusted merely because it predates this timestamp. */
  baselineAt: number
  /** Set by pause() - epoch ms the pause should end at; null for the "until restart" option
   * (see pausedBootTimeAtPause instead). Both are null while not paused. */
  pausedUntil: number | null
  /** Set only for the "until restart" pause option - the boot time recorded when the pause was
   * granted, so a real reboot (not just closing/reopening the dashboard) can be detected. */
  pausedBootTimeAtPause: number | null
}

/** What changed in the installed-programs list between a pause starting and it ending - purely
 * informational (a "recheck"), since baselineAt already trusts everything on resume regardless
 * of whether this is ever seen. Lets the admin notice something they didn't expect (a program
 * they didn't mean to install, or one that disappeared) without gating anything on it. */
export interface PauseReviewResult {
  added: InstalledProgram[]
  removed: InstalledProgram[]
}

export interface ProcessControlPauseOption {
  id: string
  minutes: number | null // null = until restart
}

export const PROCESS_CONTROL_PAUSE_OPTIONS: ProcessControlPauseOption[] = [
  { id: '10m', minutes: 10 },
  { id: '30m', minutes: 30 },
  { id: '1h', minutes: 60 },
  { id: '4h', minutes: 240 },
  { id: 'restart', minutes: null }
]

// No longer used as a default (see processControlService.ts's loadRules() migration) - an admin
// must now add trusted folders themselves, since a blanket-trusted C:\Program Files/ProgramData
// is a channel for arbitrary newly-installed software to bypass default-deny. C:\Windows is kept
// trusted (Worker.cs's Evaluate() checks it unconditionally via hiddenTrustedFolders, same as the
// app's own install directory) since OS-critical processes under it generally aren't covered by
// the registry-based Application Snapshot and blocking them could make the machine unusable - but
// it's intentionally not shown/editable here, only C:\Program Files/(x86)/ProgramData are what a
// pre-existing rules.json needs migrated away from.
export const LEGACY_DEFAULT_TRUSTED_FOLDERS = [
  'C:\\Windows',
  'C:\\Program Files',
  'C:\\Program Files (x86)',
  'C:\\ProgramData'
]

export const DEFAULT_PROCESS_CONTROL_RULES: ProcessControlRules = {
  enabled: false,
  blockedExtensions: ['.exe', '.msi'],
  trustedFolders: [],
  allowedApplications: [],
  approvedApplications: [],
  approvedComponents: [],
  approvedCatalog: [],
  excludedApprovedApplications: [],
  baselineAt: 0,
  blockedFilenames: [],
  commandPatterns: [
    'raw.githubusercontent.com',
    'pastebin.com',
    'iex ',
    'invoke-expression',
    'downloadstring',
    'downloadfile',
    'net.webclient',
    '-enc',
    '-encodedcommand',
    'frombase64string',
    'bitsadmin',
    'start-bitstransfer',
    'certutil -urlcache',
    'certutil -decode',
    'mshta',
    'regsvr32 /i:http',
    'rundll32.exe javascript:',
    'wscript.shell',
    '-windowstyle hidden',
    '-w hidden',
    '-noni ',
    'vssadmin delete shadows',
    'wmic process call create',
    'schtasks /create',
    'reg add hkcu\\software\\microsoft\\windows\\currentversion\\run',
    'add-mppreference -exclusionpath',
    'set-mppreference -disablerealtimemonitoring',
    'psexec'
  ],
  temporaryAllowlist: [],
  pausedUntil: null,
  pausedBootTimeAtPause: null
}

export type ProcessControlActivation = 'inactive' | 'pending' | 'active' | 'failed'

export interface ProcessControlStatus {
  activation: ProcessControlActivation
  rules: ProcessControlRules
}

export interface AllowAndRelaunchResult {
  ok: boolean
  error?: string
  lockedOutUntil?: number
}

export interface DisableProcessControlResult {
  ok: boolean
  status?: ProcessControlStatus
  error?: 'invalid_password' | 'locked_out' | 'too_short'
  lockedOutUntil?: number
}

export interface PauseProcessControlResult {
  ok: boolean
  status?: ProcessControlStatus
  error?: 'invalid_password' | 'locked_out' | 'too_short'
  lockedOutUntil?: number
}

export interface ProcessControlApi {
  getStatus: () => Promise<ProcessControlStatus>
  enable: () => Promise<ProcessControlStatus>
  /** Requires the admin password - turning off the one thing actually enforcing endpoint
   * protection shouldn't be a single unauthenticated click. Skipped only if no password has
   * ever been set, same fail-open-when-nothing-configured pattern as clearAllLogs/the uninstall
   * gate. */
  disable: (password: string) => Promise<DisableProcessControlResult>
  /** Temporarily disables Process Control for a chosen duration (or until the next reboot),
   * then resumes automatically and forces a logout - same password requirement as disable().
   * Only reachable via the tray's "Pause Protection" submenu, see src/main/index.ts. */
  pause: (pauseOptionId: string, password: string) => Promise<PauseProcessControlResult>
  /** Fires when the tray's "Pause Protection" was clicked and a password is needed before the
   * pause actually takes effect. */
  onPauseConfirmNeeded: (cb: (pauseOptionId: string) => void) => () => void
  /** PauseConfirmModal calls this once it closes (password confirmed, or cancelled) so the main
   * process can hide the window again if it only showed it to render this modal - see
   * requestPause() in src/main/index.ts. Prevents the LockScreen being left visible (demanding a
   * second unlock) just because a tray-triggered pause needed the window shown momentarily. */
  dismissPauseConfirm: () => void
  /** Ends an active pause early and resumes protection immediately - no password required,
   * since this only ever *increases* protection, unlike disable()/pause(). No-ops if not
   * currently paused. Surfaced as the Topbar's padlock button, enabled only while paused. */
  resumeNow: () => Promise<ProcessControlStatus>
  /** Topbar's padlock button. If a pause is active, ends it (same transition as resumeNow());
   * if already enabled, just re-scans installed applications without touching enabled. Either
   * way, the caller follows this with lock.logout() - kept as a separate method from resumeNow()
   * (used by the tray's password-free "Resume Protection" item) so the tray action never forces
   * a logout, only this Topbar action does. */
  reaffirmProtection: () => Promise<ProcessControlStatus>
  /** The applications the dashboard found already installed via the Windows uninstall registry
   * as of the last snapshot (see ApprovedApplication) - includes 'pending-review' entries with
   * no usable install location, for the UI to surface rather than silently drop. */
  getApprovedApplications: () => Promise<ApprovedApplication[]>
  /** Re-scans installed applications right now (same work enable()/resumeNow() already do) and
   * persists the result - surfaced as ProcessControlPage's "Rescan now" button. No password,
   * same tier as enable(): this only ever adds trust for what's genuinely already installed. */
  refreshApprovedApplications: () => Promise<ProcessControlStatus>
  /** History of past Application Snapshots, most recent first - see SnapshotRecord. */
  getSnapshotHistory: () => Promise<SnapshotRecord[]>
  /** All discovered components (both 'approved' and 'pending-review') for one ApprovedApplication -
   * see ApplicationComponent. */
  getComponentsForApplication: (applicationId: string) => Promise<ApplicationComponent[]>
  /** Every 'pending-review' component across all applications - powers a single review panel. */
  getPendingComponents: () => Promise<ApplicationComponent[]>
  /** Saves the current Application Snapshot's (name, publisher) pairs plus allowedApplications to
   * a JSON file the admin picks (native save dialog) - see ApprovedCatalogEntry and
   * importApprovedCatalog(). Returns false if the admin cancels the dialog. */
  exportApprovedCatalog: () => Promise<boolean>
  /** Reads a catalog file exported via exportApprovedCatalog() on another machine (admin picks it
   * via a native open dialog) and merges it in - allowedApplications entries are appended (deduped
   * by path; a path from a different machine/username just won't match anything here, which is
   * harmless, not a security issue), approvedCatalog entries merge into rules.approvedCatalog for
   * future scans/blocks to cross-check against (see ApprovedApplication.inCatalog and
   * pollEvents()'s auto-heal check). Returns the unchanged status if cancelled or the file isn't
   * valid JSON in the expected shape. */
  importApprovedCatalog: () => Promise<ProcessControlStatus>
  /** "โปรแกรมที่ได้รับอนุมัติ" panel's remove button - stops trusting this application's install
   * folder even though Windows still reports it installed (see ApprovedApplication.excluded /
   * ProcessControlRules.excludedApprovedApplications). No password: same tier as editing
   * allowedApplications, this only ever *reduces* what's trusted. Survives future rescans until
   * includeApprovedApplication() is called for the same (name, publisher). */
  excludeApprovedApplication: (name: string, publisher: string | null) => Promise<ProcessControlStatus>
  /** Reverses excludeApprovedApplication() - re-trusts the application on the next check, no
   * rescan needed since the underlying Application Snapshot data was never deleted. */
  includeApprovedApplication: (name: string, publisher: string | null) => Promise<ProcessControlStatus>
  /** Re-trusts a 'pending-review' component at its *current* on-disk fingerprint - the admin
   * looked at the signer-mismatch info and decided to trust the replacement anyway. No password:
   * same tier as editing allowedApplications, not disable()'s tier - this is "trust this file",
   * not "turn off enforcement". */
  approveModifiedComponent: (componentId: string) => Promise<ProcessControlStatus>
  /** Bulk version of approveModifiedComponent() - same no-password tier, one persist/emit at the
   * end instead of one per item, for the pending-components panel's "approve selected/all". */
  approveModifiedComponents: (componentIds: string[]) => Promise<ProcessControlStatus>
  /** Starts a Learning Mode session for a manually-picked exe (reuses pickExecutablePath()) -
   * see LearningSessionStatus and learningMode.ts. Polling-based, needs no elevation. */
  startLearningMode: (exePath: string) => Promise<LearningSessionStatus>
  /** Ends the active session and returns its final discovered-paths list for review - the admin
   * picks which of these to trust via approveLearnedComponents(). */
  stopLearningMode: () => Promise<LearningSessionStatus>
  onLearningSessionUpdate: (cb: (status: LearningSessionStatus) => void) => () => void
  /** Appends each approved path to allowedApplications - exactly the existing manual "Browse..."
   * shape, so learned components need no new enforcement path in Worker.cs. */
  approveLearnedComponents: (paths: string[]) => Promise<ProcessControlStatus>
  updateRules: (rules: ProcessControlRules) => Promise<ProcessControlStatus>
  allowAndRelaunch: (blockedEventId: string, password: string) => Promise<AllowAndRelaunchResult>
  /** BlockedNotificationBanner's "Add" button - appends the blocked path to allowedApplications
   * immediately (exact path, same manual-add shape as "Browse..."), so it's trusted for future
   * launches right away. No password - same tier as editing allowedApplications on the Process
   * Control page, not disable()'s tier. No-ops (returns the unchanged status) if path is null. */
  addAllowedApplication: (path: string) => Promise<ProcessControlStatus>
  /** Bulk version of addAllowedApplication() - null/empty paths are silently skipped (nothing to
   * add for a "parent-blocked" cascade child whose own path couldn't be resolved), one
   * persist/emit at the end instead of one per item - for the recent-blocked list's "add
   * selected/all". */
  addAllowedApplications: (paths: Array<string | null>) => Promise<ProcessControlStatus>
  /** Opens a native file picker filtered to .exe/.msi, so an app can be added to
   * allowedApplications by browsing to its executable instead of typing the path by hand.
   * Returns null if the admin cancels. */
  pickExecutablePath: () => Promise<string | null>
  /** Fires once, shortly after a pause ends (manually via resumeNow() or automatically once its
   * timer/reboot condition is met), with whatever changed in the installed-programs list
   * compared to when the pause started. Purely informational - see PauseReviewResult - never
   * gates anything and needs no password, unlike the old per-app approval flow this replaced. */
  onPauseReviewReady: (cb: (diff: PauseReviewResult) => void) => () => void
  onStatusChanged: (cb: (status: ProcessControlStatus) => void) => () => void
  onBlocked: (cb: (event: ProcessBlockedEvent) => void) => () => void
}
