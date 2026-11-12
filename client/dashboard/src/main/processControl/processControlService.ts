import { app, shell } from 'electron'
import { execFile } from 'child_process'
import { randomUUID } from 'crypto'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'fs'
import { stat } from 'fs/promises'
import { join, dirname } from 'path'
import { uptime } from 'os'
import type {
  AllowAndRelaunchResult,
  AllowedApplication,
  ApplicationComponent,
  ApprovedApplication,
  ApprovedCatalogEntry,
  LearningSessionStatus,
  PauseReviewResult,
  ProcessBlockedEvent,
  ProcessControlActivation,
  ProcessControlRules,
  ProcessControlStatus,
  SnapshotRecord
} from '@shared/processControl'
import {
  DEFAULT_PROCESS_CONTROL_RULES,
  LEGACY_DEFAULT_TRUSTED_FOLDERS,
  PROCESS_CONTROL_PAUSE_OPTIONS
} from '@shared/processControl'
import type { LogEvent } from '@shared/monitoring'
import type { InstalledProgram } from '@shared/systemInfo'
import { LogStore } from '../monitoring/logStore'
import { RUSTDESK_INSTALL_DIR, rustDeskSetupDir } from '../remoteSupport/remoteSupport'
import { getInstalledPrograms } from '../systemInfo/systemInfoService'
import * as applicationDb from './applicationDb'
import { discoverExecutables, getFileIdentities, hashFile } from './fileIdentity'
import { LearningModeSession } from './learningMode'
import type { LockManager } from '../lock/lockManager'

const POLL_INTERVAL_MS = 3_000
const HEARTBEAT_FRESH_MS = 10_000
const RECENT_BLOCKED_LIMIT = 20
const ALLOWLIST_GRACE_MINUTES = 5
// Tolerates normal clock drift/NTP adjustments when checking whether a real reboot happened
// since a "pause until restart" was granted - see resumeFromPause().
const BOOT_TIME_TOLERANCE_MS = 5_000

function currentBootTimeMs(): number {
  return Date.now() - uptime() * 1000
}

// Case-insensitive (name, publisher) identity used to match an ApprovedApplication against an
// imported ApprovedCatalogEntry - see getApprovedApplications()/autoHealFromCatalog().
function catalogKey(name: string, publisher: string | null): string {
  return `${name.toLowerCase()}|${(publisher ?? '').toLowerCase()}`
}

// Shared with the separate `process-control-service` .NET Windows Service (see its Worker.cs),
// which runs continuously as LocalSystem from boot and only *acts* when rules.enabled is true.
// It talks to this unprivileged Electron process purely through these files under ProgramData -
// a LocalSystem service and a normal user session can't share stdio, and ProgramData (not the
// dashboard's own per-user userData) is the correct shared spot since LocalSystem has no
// meaningful per-user profile of its own.
function processControlDataDir(): string {
  const programData = process.env.ProgramData ?? 'C:\\ProgramData'
  return join(programData, 'ITAssetSync', 'ProcessControl')
}

export class ProcessControlService {
  private dir: string
  private rulesPath: string
  private eventsPath: string
  private heartbeatPath: string

  private rules: ProcessControlRules
  private activation: ProcessControlActivation = 'inactive'
  private recentBlocked: ProcessBlockedEvent[] = []
  private logStore = new LogStore()
  private lockManager: LockManager
  private pollTimer: ReturnType<typeof setInterval> | null = null
  private learningSession = new LearningModeSession()
  // Set by loadRules() - the dashboard's own install folder is always trusted already, but
  // component discovery skips it entirely too (see refreshApprovedApplications()): no reason to
  // hash/fingerprint the app's own files at all, and it keeps the "the dashboard can never block
  // itself" guarantee obvious by construction, not just as an emergent property of pending-review
  // components being excluded from enforcement.
  private ownDir = ''
  // Always-trusted paths that deliberately never appear in rules.trustedFolders (what the
  // renderer's editable "trusted folders" list shows/round-trips) - the admin must not be able to
  // accidentally (or, if the dashboard were ever compromised while unlocked, deliberately) delete
  // the dashboard's own self-trust or the OS-critical C:\Windows entry via that editor's X
  // button. Recomputed fresh on every loadRules() rather than trusted from a prior rules.json, so
  // this is never at the mercy of what got persisted last time. Mirrored into rules.json only at
  // persist time (see persistRules()) for Worker.cs to read - this.rules itself, and therefore
  // every getStatus() the renderer sees, never contains it.
  private hiddenTrustedFolders: string[] = []

  private statusListeners: Array<(status: ProcessControlStatus) => void> = []
  private blockedListeners: Array<(event: ProcessBlockedEvent) => void> = []
  private logListeners: Array<(event: LogEvent) => void> = []
  private pauseExpiredListeners: Array<() => void> = []
  private pauseReviewListeners: Array<(diff: PauseReviewResult) => void> = []
  // Snapshot of installed programs taken when a pause starts (see pause()), diffed against the
  // current list once the pause ends (see checkPauseReview()) purely so the admin can see what
  // changed - unlike the old per-app approval flow this replaced, nothing is gated on it;
  // refreshApprovedApplications() already trusts everything installed on resume regardless of
  // whether this is ever seen.
  private pauseSnapshot: InstalledProgram[] | null = null

  constructor(lockManager: LockManager) {
    this.lockManager = lockManager
    this.dir = processControlDataDir()
    if (!existsSync(this.dir)) {
      mkdirSync(this.dir, { recursive: true })
      this.grantAuthenticatedUsersAccess()
    }
    this.rulesPath = join(this.dir, 'rules.json')
    this.eventsPath = join(this.dir, 'events.jsonl')
    this.heartbeatPath = join(this.dir, 'heartbeat.json')
    this.rules = this.loadRules()
    // Catches a pause that should have already resumed (e.g. the machine actually rebooted
    // while the dashboard wasn't running to catch it in real time - see resumeFromPause()).
    this.checkPauseExpiry()
    this.persistRules()
  }

  private grantAuthenticatedUsersAccess(): void {
    // Best-effort: whichever side (this dashboard or the LocalSystem service) creates the
    // shared folder first should make sure the other side can still read/write it.
    // *S-1-5-11 is the well-known SID for "Authenticated Users" (locale-independent).
    const env = { ...process.env }
    delete env.ELECTRON_RUN_AS_NODE
    execFile('icacls.exe', [this.dir, '/grant', '*S-1-5-11:(OI)(CI)M'], { env }, () => {
      // ignore failures - if this process created the folder, it already owns it
    })
  }

  private loadRules(): ProcessControlRules {
    let rules: ProcessControlRules
    if (!existsSync(this.rulesPath)) {
      rules = { ...DEFAULT_PROCESS_CONTROL_RULES }
    } else {
      try {
        // hiddenTrustedFolders is written to this file (see persistRules()) purely for Worker.cs
        // to read - deliberately dropped here rather than spread into `rules`, or it would ride
        // along in getStatus() and leak back to the renderer. It's about to be recomputed fresh
        // below regardless.
        const { hiddenTrustedFolders: _ignored, ...json } = JSON.parse(readFileSync(this.rulesPath, 'utf-8'))
        rules = { ...DEFAULT_PROCESS_CONTROL_RULES, ...json }
      } catch {
        rules = { ...DEFAULT_PROCESS_CONTROL_RULES }
      }
    }

    // The app's own install directory must always be trusted, or the dashboard could end up
    // blocking itself (or its own updater, if one is added later) - and C:\Windows stays trusted
    // so OS-critical processes (largely absent from the registry-based Application Snapshot)
    // don't get caught by default-deny. Both live in hiddenTrustedFolders, not the editable
    // trustedFolders list - see that field's doc comment.
    const ownDir = dirname(app.getPath('exe'))
    this.ownDir = ownDir
    // RustDesk (Remote Support) and the folder its setup/update installer runs from are trusted
    // too, or turning Process Control on would block remote support and its update button. Both
    // are under Program Files, so only an admin can put a file there.
    this.hiddenTrustedFolders = [ownDir, 'C:\\Windows', RUSTDESK_INSTALL_DIR, rustDeskSetupDir(app.getPath('exe'))]

    // Migration: trustedFolders used to default to (and, for ownDir, unconditionally include) the
    // exact entries hiddenTrustedFolders now covers instead. Strip them out of whatever an
    // existing rules.json already persisted, so an upgrade doesn't leave stale, now-redundant
    // chips sitting in the admin-editable list (also covers dev-mode ownDir artifacts, which
    // differ from run to run - `npm run dev` vs. a `dist/win-unpacked` build - so any of them
    // could be lingering from a previous session, not just the one this run currently resolves).
    const isOwnDirArtifact = (folder: string): boolean => {
      const lower = folder.toLowerCase()
      return lower.endsWith('\\node_modules\\electron\\dist') || lower.endsWith('\\dist\\win-unpacked')
    }
    rules = {
      ...rules,
      trustedFolders: rules.trustedFolders.filter(
        (folder) =>
          !LEGACY_DEFAULT_TRUSTED_FOLDERS.includes(folder) &&
          folder.toLowerCase() !== ownDir.toLowerCase() &&
          !isOwnDirArtifact(folder)
      )
    }

    // baselineAt is display-only now (see shared/processControl.ts) - still fine to backfill it
    // on an old rules.json so the "last scanned" label isn't blank until the next real snapshot.
    if (!rules.baselineAt) {
      rules = { ...rules, baselineAt: Date.now() }
    }

    // Migration guard: a rules.json from before approvedApplications existed has it missing.
    // Deliberately fail *closed* here (empty list, trusting nothing beyond trustedFolders/
    // allowedApplications) rather than the old baselineAt guard's fail-open behavior - blanket-
    // trusting everything already on disk is exactly the bug this feature replaces. start()
    // kicks off a real refreshApprovedApplications() immediately after construction, so this is
    // only a several-second gap on upgrade, not a lasting regression.
    if (!rules.approvedApplications) {
      rules = { ...rules, approvedApplications: [] }
    }
    return rules
  }

  private persistRules(): void {
    // hiddenTrustedFolders rides along in the file for Worker.cs to read, but is deliberately not
    // part of this.rules (see that field's doc comment) - it must never flow back out through
    // getStatus() to the renderer, or the "hidden" guarantee only holds until the next Save.
    // RustDesk's own files are left out of the tamper fingerprints: its update button replaces
    // them, and a "modified component" block would cut off remote support right after updating.
    const rustDeskPrefix = RUSTDESK_INSTALL_DIR.toLowerCase() + '\\'
    const onDisk = {
      ...this.rules,
      approvedComponents: (this.rules.approvedComponents ?? []).filter(
        (c) => !c.path.toLowerCase().startsWith(rustDeskPrefix)
      ),
      hiddenTrustedFolders: this.hiddenTrustedFolders
    }
    writeFileSync(this.rulesPath, JSON.stringify(onDisk), 'utf-8')
  }

  private setActivation(next: ProcessControlActivation): void {
    if (this.activation === next) return
    this.activation = next
    this.emitStatus()
  }

  private emitStatus(): void {
    const status = this.getStatus()
    this.statusListeners.forEach((cb) => cb(status))
  }

  getStatus(): ProcessControlStatus {
    return { activation: this.activation, rules: this.rules }
  }

  onStatusChanged(cb: (status: ProcessControlStatus) => void): () => void {
    this.statusListeners.push(cb)
    return () => {
      this.statusListeners = this.statusListeners.filter((l) => l !== cb)
    }
  }

  onBlocked(cb: (event: ProcessBlockedEvent) => void): () => void {
    this.blockedListeners.push(cb)
    return () => {
      this.blockedListeners = this.blockedListeners.filter((l) => l !== cb)
    }
  }

  onLogEvent(cb: (event: LogEvent) => void): () => void {
    this.logListeners.push(cb)
    return () => {
      this.logListeners = this.logListeners.filter((l) => l !== cb)
    }
  }

  /** Fires when an active pause (see pause()) has just resumed protection automatically - the
   * caller (src/main/index.ts) uses this to force a logout as a checkpoint, since the admin may
   * not be watching when the timer runs out. */
  onPauseExpired(cb: () => void): () => void {
    this.pauseExpiredListeners.push(cb)
    return () => {
      this.pauseExpiredListeners = this.pauseExpiredListeners.filter((l) => l !== cb)
    }
  }

  /** See pauseSnapshot's comment - fires once, shortly after a pause ends, with whatever
   * changed in the installed-programs list while it was active. */
  onPauseReviewReady(cb: (diff: PauseReviewResult) => void): () => void {
    this.pauseReviewListeners.push(cb)
    return () => {
      this.pauseReviewListeners = this.pauseReviewListeners.filter((l) => l !== cb)
    }
  }

  start(): void {
    this.pollTimer = setInterval(() => this.poll(), POLL_INTERVAL_MS)
    this.poll()
    // Self-heals the fail-closed migration guard in loadRules() within a few seconds of startup,
    // rather than waiting for the next enable()/resumeNow() to populate approvedApplications.
    if (this.rules.enabled && this.rules.approvedApplications.length === 0) {
      void this.refreshApprovedApplications()
    }
  }

  stop(): void {
    if (this.pollTimer) clearInterval(this.pollTimer)
    // Nothing to shut down here - the ITAssetSyncProcessControl Windows Service is independent
    // of this dashboard process and keeps running (idle, since rules.enabled is unaffected by
    // the dashboard quitting) until the machine tells it otherwise.
  }

  // Enable/disable is now just a policy flag: the Windows Service already runs continuously
  // from boot and reads rules.json fresh on every detected process start, so there is no
  // elevation prompt or process to launch here anymore - the whole reason for that redesign was
  // avoiding the "hidden PowerShell that appears and starts killing processes" pattern that
  // antivirus behavioral heuristics flag as suspicious.
  async enable(): Promise<ProcessControlStatus> {
    // Scan-then-enable, deliberately in this order (found and fixed after a real report: an
    // already-installed app - LINE - couldn't be opened at all right after turning protection
    // on). This used to persist enabled:true FIRST and only then await
    // refreshApprovedApplications() - but that scan (a registry query plus per-app component
    // hashing) is not instant, and the always-on Windows Service reads whatever rules.json says
    // the instant it changes. Any process launched in that window read enabled:true against the
    // still-stale (possibly empty, on a fresh enable) approvedApplications list and got wrongly
    // killed as "not-approved", even though the app had been installed long before protection was
    // turned on. Awaiting the scan before flipping/persisting enabled closes that window - Worker.cs
    // never observes enabled:true without the fresh snapshot that goes with it.
    await this.refreshApprovedApplications()
    this.rules = {
      ...this.rules,
      enabled: true,
      pausedUntil: null,
      pausedBootTimeAtPause: null
    }
    this.persistRules()
    this.emitStatus()
    this.poll()
    return this.getStatus()
  }

  disable(): ProcessControlStatus {
    this.rules = { ...this.rules, enabled: false, pausedUntil: null, pausedBootTimeAtPause: null }
    this.persistRules()
    this.setActivation('inactive')
    return this.getStatus()
  }

  /** Queries the Windows uninstall registry (getInstalledPrograms(), same source Control Panel's
   * "Programs and Features" reads) and records the result as the current Application Snapshot -
   * see shared/processControl.ts's ApprovedApplication. Persists the richer record to SQLite
   * (applicationDb.ts, per-user) and mirrors the flat, enforcement-relevant part (installLocation
   * per approved app) into rules.json for Worker.cs. This - not a timestamp - is what "already
   * installed before protection was turned on" means now. */
  async refreshApprovedApplications(): Promise<void> {
    const programs = await getInstalledPrograms()
    const upserted = applicationDb.upsertApplications(programs)
    applicationDb.recordSnapshot(upserted.length)

    for (const application of upserted) {
      if (
        application.status === 'approved' &&
        application.installLocation &&
        application.installLocation.toLowerCase() !== this.ownDir.toLowerCase()
      ) {
        await this.discoverComponentsFor(application.id, application.installLocation)
      }
    }

    this.rules = {
      ...this.rules,
      approvedApplications: this.computeApprovedApplicationsMirror(),
      approvedComponents: applicationDb.listAllApprovedComponents(),
      baselineAt: Date.now()
    }
    this.persistRules()
    this.emitStatus()
  }

  /** Discovers this application's .exe components (fileIdentity.discoverExecutables()) and
   * reconciles each against what's already known in SQLite - only hashes/checks a signature for
   * a file whose (size, mtime) changed since it was last recorded, per the performance
   * requirement (unchanged files are a pure cache hit, no I/O beyond one stat). A changed file is
   * the update-policy decision: auto-approved if it's validly signed by the same signer as
   * before, otherwise held as 'pending-review' until the admin calls approveModifiedComponent(). */
  private async discoverComponentsFor(applicationId: string, installLocation: string): Promise<void> {
    const { paths, truncated } = await discoverExecutables(installLocation)
    applicationDb.setComponentsTruncated(applicationId, truncated)

    const toIdentify: string[] = []
    const statResults = new Map<string, { sizeBytes: number; mtimeTicks: number }>()
    for (const path of paths) {
      try {
        const info = await stat(path)
        const sizeBytes = info.size
        // Floored to a whole millisecond - Node's mtimeMs can carry a fractional part (NTFS
        // timestamps have 100ns resolution) that Worker.cs's DateTimeOffset.ToUnixTimeMilliseconds()
        // truncates away when it reads the same file's LastWriteTimeUtc; without matching
        // rounding here, an unchanged file could spuriously look "changed" on every comparison.
        const mtimeTicks = Math.floor(info.mtimeMs)
        statResults.set(path, { sizeBytes, mtimeTicks })
        const existing = applicationDb.getComponentByPath(path)
        if (!existing || existing.sizeBytes !== sizeBytes || existing.mtimeTicks !== mtimeTicks) {
          toIdentify.push(path)
        }
      } catch {
        // File vanished between discovery and stat (e.g. a temp helper that already exited) -
        // skip it rather than failing the whole application's discovery pass.
      }
    }

    if (toIdentify.length === 0) return
    const identities = await getFileIdentities(toIdentify)

    for (const path of toIdentify) {
      const stats = statResults.get(path)
      if (!stats) continue
      const identity = identities.get(path)
      const sha256 = await hashFile(path).catch(() => null)
      if (!sha256) continue
      const existing = applicationDb.getComponentByPath(path)

      if (!existing) {
        applicationDb.upsertApprovedComponent({
          applicationId,
          filePath: path,
          sizeBytes: stats.sizeBytes,
          mtimeTicks: stats.mtimeTicks,
          sha256,
          signatureStatus: identity?.signatureStatus ?? 'unknown',
          signerName: identity?.signerName ?? null,
          fileVersion: identity?.fileVersion ?? null,
          productName: identity?.productName ?? null
        })
        continue
      }

      // Known path, but (size, mtime) changed since we last recorded it - update policy: only
      // auto-trust the replacement if it's validly signed by the *same* signer as before.
      const signerUnchanged =
        identity?.signatureStatus === 'valid' &&
        identity.signerName !== null &&
        identity.signerName === existing.signerName
      if (signerUnchanged) {
        applicationDb.upsertApprovedComponent({
          applicationId,
          filePath: path,
          sizeBytes: stats.sizeBytes,
          mtimeTicks: stats.mtimeTicks,
          sha256,
          signatureStatus: identity.signatureStatus,
          signerName: identity.signerName,
          fileVersion: identity?.fileVersion ?? null,
          productName: identity?.productName ?? null
        })
      } else {
        applicationDb.markComponentPendingReview(path, {
          sizeBytes: stats.sizeBytes,
          mtimeTicks: stats.mtimeTicks,
          sha256,
          signatureStatus: identity?.signatureStatus ?? 'unknown',
          signerName: identity?.signerName ?? null
        })
      }
    }
  }

  getApprovedApplications(): ApprovedApplication[] {
    const catalogSet = new Set(this.rules.approvedCatalog.map((c) => catalogKey(c.name, c.publisher)))
    const excludedSet = new Set(this.rules.excludedApprovedApplications.map((e) => catalogKey(e.name, e.publisher)))
    return applicationDb.listApplications().map((a) => ({
      ...a,
      inCatalog: catalogSet.has(catalogKey(a.name, a.publisher)),
      excluded: excludedSet.has(catalogKey(a.name, a.publisher))
    }))
  }

  /** What actually gets mirrored into rules.json's approvedApplications for Worker.cs to check
   * installLocation against - the full SQLite snapshot minus anything the admin explicitly
   * excluded (see excludeApprovedApplication()/ApprovedApplication.excluded). Re-derived (not
   * just filtered once at scan time) so excludeApprovedApplication()/includeApprovedApplication()
   * can update trust immediately without needing a full rescan. */
  private computeApprovedApplicationsMirror(): ApprovedApplication[] {
    const excludedSet = new Set(this.rules.excludedApprovedApplications.map((e) => catalogKey(e.name, e.publisher)))
    return applicationDb
      .listApplications()
      .filter((a) => a.status === 'approved' && !excludedSet.has(catalogKey(a.name, a.publisher)))
  }

  /** See AppApi's excludeApprovedApplication doc comment. */
  excludeApprovedApplication(name: string, publisher: string | null): ProcessControlStatus {
    const key = catalogKey(name, publisher)
    const alreadyExcluded = this.rules.excludedApprovedApplications.some((e) => catalogKey(e.name, e.publisher) === key)
    if (!alreadyExcluded) {
      this.rules = {
        ...this.rules,
        excludedApprovedApplications: [...this.rules.excludedApprovedApplications, { name, publisher }]
      }
      this.rules = { ...this.rules, approvedApplications: this.computeApprovedApplicationsMirror() }
      this.persistRules()
      this.emitStatus()
    }
    return this.getStatus()
  }

  /** See AppApi's includeApprovedApplication doc comment. */
  includeApprovedApplication(name: string, publisher: string | null): ProcessControlStatus {
    const key = catalogKey(name, publisher)
    const next = this.rules.excludedApprovedApplications.filter((e) => catalogKey(e.name, e.publisher) !== key)
    if (next.length !== this.rules.excludedApprovedApplications.length) {
      this.rules = { ...this.rules, excludedApprovedApplications: next }
      this.rules = { ...this.rules, approvedApplications: this.computeApprovedApplicationsMirror() }
      this.persistRules()
      this.emitStatus()
    }
    return this.getStatus()
  }

  /** Pure data prep for exportApprovedCatalog() - the actual save-dialog/file-write lives in
   * src/main/index.ts (same split as pickExecutablePath()). Every currently-known application
   * (not just 'pending-review' ones) is included as a (name, publisher) pair, since even an
   * 'approved' one here might land as 'pending-review' on a different machine (see the LINE/Chrome
   * findings this feature exists for) - the catalog's whole point is being useful for exactly that
   * case. allowedApplications rides along too, even though its exact paths may not resolve to
   * anything on a different machine/username - see ApprovedCatalogEntry's doc comment. */
  buildCatalogExport(): { approvedCatalog: ApprovedCatalogEntry[]; allowedApplications: AllowedApplication[] } {
    const seen = new Set<string>()
    const approvedCatalog: ApprovedCatalogEntry[] = []
    for (const app of applicationDb.listApplications()) {
      const key = catalogKey(app.name, app.publisher)
      if (seen.has(key)) continue
      seen.add(key)
      approvedCatalog.push({ name: app.name, publisher: app.publisher })
    }
    return { approvedCatalog, allowedApplications: this.rules.allowedApplications }
  }

  /** Merges a catalog previously exported on another machine (see buildCatalogExport()) - the
   * actual open-dialog/file-read lives in src/main/index.ts. approvedCatalog entries are deduped
   * by (name, publisher); allowedApplications entries reuse the same path-dedup as
   * addAllowedApplications(). One persist/emit at the end. */
  applyCatalogImport(data: {
    approvedCatalog?: ApprovedCatalogEntry[]
    allowedApplications?: Array<{ label?: string; path: string }>
  }): ProcessControlStatus {
    const existingCatalogKeys = new Set(this.rules.approvedCatalog.map((c) => catalogKey(c.name, c.publisher)))
    const catalogAdditions: ApprovedCatalogEntry[] = []
    for (const entry of data.approvedCatalog ?? []) {
      if (!entry?.name) continue
      const key = catalogKey(entry.name, entry.publisher ?? null)
      if (existingCatalogKeys.has(key)) continue
      existingCatalogKeys.add(key)
      catalogAdditions.push({ name: entry.name, publisher: entry.publisher ?? null })
    }
    if (catalogAdditions.length > 0) {
      this.rules = { ...this.rules, approvedCatalog: [...this.rules.approvedCatalog, ...catalogAdditions] }
    }
    if (data.allowedApplications && data.allowedApplications.length > 0) {
      // addAllowedApplications() already persists+emits on its own when it makes a change - fine
      // to call it here even though the catalog merge above hasn't persisted yet, since it always
      // spreads from the latest this.rules first.
      return this.addAllowedApplications(data.allowedApplications.map((a) => a.path))
    }
    if (catalogAdditions.length > 0) {
      this.persistRules()
      this.emitStatus()
    }
    return this.getStatus()
  }

  getSnapshotHistory(): SnapshotRecord[] {
    return applicationDb.listSnapshotHistory()
  }

  getComponentsForApplication(applicationId: string): ApplicationComponent[] {
    return applicationDb.listComponentsForApplication(applicationId)
  }

  getPendingComponents(): ApplicationComponent[] {
    return applicationDb.listPendingComponents()
  }

  /** The admin reviewed a 'pending-review' component's candidate signer info and decided to
   * trust it anyway - see applicationDb.approveModifiedComponent(). No password: same tier as
   * editing allowedApplications, this is "trust this file", not "turn off enforcement". */
  approveModifiedComponent(componentId: string): ProcessControlStatus {
    return this.approveModifiedComponents([componentId])
  }

  /** Bulk version - see AppApi's approveModifiedComponents doc comment. */
  approveModifiedComponents(componentIds: string[]): ProcessControlStatus {
    let anyUpdated = false
    for (const componentId of componentIds) {
      if (applicationDb.approveModifiedComponent(componentId)) anyUpdated = true
    }
    if (anyUpdated) {
      this.rules = { ...this.rules, approvedComponents: applicationDb.listAllApprovedComponents() }
      this.persistRules()
      this.emitStatus()
    }
    return this.getStatus()
  }

  startLearningMode(exePath: string): LearningSessionStatus {
    return this.learningSession.start(exePath)
  }

  stopLearningMode(): LearningSessionStatus {
    return this.learningSession.stop()
  }

  onLearningSessionUpdate(cb: (status: LearningSessionStatus) => void): () => void {
    return this.learningSession.onUpdate(cb)
  }

  /** Appends each approved learned path to allowedApplications - the exact existing manual-add
   * shape, so Learning Mode needs no new Worker.cs enforcement path at all. */
  approveLearnedComponents(paths: string[]): ProcessControlStatus {
    const existingPaths = new Set(this.rules.allowedApplications.map((a) => a.path.toLowerCase()))
    const additions: AllowedApplication[] = paths
      .filter((path) => !existingPaths.has(path.toLowerCase()))
      .map((path) => {
        const fileName = path.split('\\').pop() ?? path
        return {
          id: randomUUID(),
          label: fileName.replace(/\.(exe|msi)$/i, ''),
          path,
          addedAt: Date.now()
        }
      })
    if (additions.length > 0) {
      this.rules = { ...this.rules, allowedApplications: [...this.rules.allowedApplications, ...additions] }
      this.persistRules()
      this.emitStatus()
    }
    return this.getStatus()
  }

  /** BlockedNotificationBanner's "Add" button - same manual-add shape as the rule editor's
   * "Browse..." button (exact file path, no folder/prefix trust), just triggered from the toast
   * instead of the Process Control page. Applied and persisted immediately - no separate
   * pending/review step, and no password, matching how manually adding to allowedApplications
   * already works on that page. */
  addAllowedApplication(path: string | null): ProcessControlStatus {
    return this.addAllowedApplications([path])
  }

  /** Bulk version - see AppApi's addAllowedApplications doc comment. */
  addAllowedApplications(paths: Array<string | null>): ProcessControlStatus {
    const existingPaths = new Set(this.rules.allowedApplications.map((a) => a.path.toLowerCase()))
    const additions: AllowedApplication[] = []
    for (const path of paths) {
      if (!path || existingPaths.has(path.toLowerCase())) continue
      existingPaths.add(path.toLowerCase())
      const fileName = path.split('\\').pop() ?? path
      additions.push({
        id: randomUUID(),
        label: fileName.replace(/\.(exe|msi)$/i, ''),
        path,
        addedAt: Date.now()
      })
    }
    if (additions.length > 0) {
      this.rules = { ...this.rules, allowedApplications: [...this.rules.allowedApplications, ...additions] }
      this.persistRules()
      this.emitStatus()
    }
    return this.getStatus()
  }

  /** Topbar's padlock button - see AppApi's reaffirmProtection doc comment. */
  async reaffirmProtection(): Promise<ProcessControlStatus> {
    const isPaused = !this.rules.enabled && (this.rules.pausedUntil !== null || this.rules.pausedBootTimeAtPause !== null)
    if (isPaused) {
      return this.resumeNow()
    }
    if (this.rules.enabled) {
      await this.refreshApprovedApplications()
    }
    return this.getStatus()
  }

  /** Temporarily disables enforcement for a chosen duration (or until the next reboot for the
   * 'restart' option), then resumes automatically - see checkPauseExpiry()/resumeFromPause().
   * Meaningful while enabled, or while already paused (picking a new duration restarts the
   * timer from now with that option, replacing the previous one) - a no-op only during a genuine
   * manual disable(). */
  pause(pauseOptionId: string): ProcessControlStatus {
    const isPaused = !this.rules.enabled && (this.rules.pausedUntil !== null || this.rules.pausedBootTimeAtPause !== null)
    if (!this.rules.enabled && !isPaused) return this.getStatus()
    const option = PROCESS_CONTROL_PAUSE_OPTIONS.find((o) => o.id === pauseOptionId)
    if (!option) return this.getStatus()
    this.rules = {
      ...this.rules,
      enabled: false,
      pausedUntil: option.minutes === null ? null : Date.now() + option.minutes * 60_000,
      pausedBootTimeAtPause: option.minutes === null ? currentBootTimeMs() : null
    }
    this.persistRules()
    this.setActivation('inactive')
    // Fire-and-forget: captures what's installed right as the pause begins, purely so it can be
    // diffed against what's installed once the pause ends (see checkPauseReview()) for the
    // admin's information. If a resume happens to race ahead of this resolving, the diff is just
    // skipped for that pause - an acceptable gap, not a correctness issue (nothing is gated on it).
    // Skipped when re-pausing while already paused - the snapshot from the original pause() call
    // is still what should be diffed against on resume, not a mid-pause moment.
    if (!isPaused) {
      void this.captureInstalledSnapshot()
    }
    return this.getStatus()
  }

  private async captureInstalledSnapshot(): Promise<void> {
    this.pauseSnapshot = await getInstalledPrograms()
  }

  /** Diffs the installed-programs list against the snapshot taken when the pause started (see
   * pause()/captureInstalledSnapshot()) and notifies onPauseReviewReady listeners with whatever
   * was added or removed in between - purely informational, see PauseReviewResult. */
  private async checkPauseReview(): Promise<void> {
    const before = this.pauseSnapshot
    this.pauseSnapshot = null
    if (!before) return
    const after = await getInstalledPrograms()
    const key = (p: InstalledProgram): string => `${p.name}|${p.version}|${p.publisher}`
    const beforeKeys = new Set(before.map(key))
    const afterKeys = new Set(after.map(key))
    const added = after.filter((p) => !beforeKeys.has(key(p)))
    const removed = before.filter((p) => !afterKeys.has(key(p)))
    if (added.length > 0 || removed.length > 0) {
      this.pauseReviewListeners.forEach((cb) => cb({ added, removed }))
    }
  }

  /** Ends an active pause early, e.g. the admin finished whatever they paused for and wants
   * protection back before the timer/reboot condition is met. Unlike the automatic expiry path
   * (resumeFromPause()), this doesn't fire onPauseExpired listeners - there's no need to force a
   * logout as a "were you watching?" checkpoint when the admin just clicked this themselves. */
  async resumeNow(): Promise<ProcessControlStatus> {
    // Guards against ever re-enabling a *manual* disable() via this password-free action -
    // only an active pause (pausedUntil or pausedBootTimeAtPause set) qualifies.
    const isPaused = !this.rules.enabled && (this.rules.pausedUntil !== null || this.rules.pausedBootTimeAtPause !== null)
    if (!isPaused) return this.getStatus()
    // Scan-then-enable ordering - see enable()'s comment for why this must happen before
    // persisting enabled:true, not after.
    await this.refreshApprovedApplications()
    this.rules = {
      ...this.rules,
      enabled: true,
      pausedUntil: null,
      pausedBootTimeAtPause: null
    }
    this.persistRules()
    this.emitStatus()
    this.poll()
    void this.checkPauseReview()
    return this.getStatus()
  }

  /** Checked on startup and every poll tick - resumes protection once a pause's duration has
   * elapsed, or once a real reboot is detected for the "until restart" option (comparing boot
   * times, not just the dashboard being reopened). */
  private checkPauseExpiry(): void {
    if (this.rules.enabled) return
    const { pausedUntil, pausedBootTimeAtPause } = this.rules
    if (pausedUntil !== null && Date.now() >= pausedUntil) {
      void this.resumeFromPause()
    } else if (pausedUntil === null && pausedBootTimeAtPause !== null) {
      if (Math.abs(currentBootTimeMs() - pausedBootTimeAtPause) > BOOT_TIME_TOLERANCE_MS) {
        void this.resumeFromPause()
      }
    }
  }

  private async resumeFromPause(): Promise<void> {
    // Scan-then-enable ordering - see enable()'s comment. This one used to be worse than
    // resumeNow()'s version of the same bug: refreshApprovedApplications() was fire-and-forget
    // (not awaited at all), so enabled:true could sit in rules.json against a stale snapshot for
    // however long the scan happened to take, with no fixed upper bound.
    await this.refreshApprovedApplications()
    this.rules = { ...this.rules, enabled: true, pausedUntil: null, pausedBootTimeAtPause: null }
    this.persistRules()
    this.emitStatus()
    this.pauseExpiredListeners.forEach((cb) => cb())
    void this.checkPauseReview()
  }

  updateRules(partial: {
    blockedExtensions: string[]
    trustedFolders: string[]
    allowedApplications: AllowedApplication[]
    blockedFilenames: string[]
    commandPatterns: string[]
  }): ProcessControlStatus {
    this.rules = { ...this.rules, ...partial }
    this.persistRules()
    this.emitStatus()
    return this.getStatus()
  }

  allowAndRelaunch(blockedEventId: string, password: string): AllowAndRelaunchResult {
    const check = this.lockManager.attemptVerifyPassword(password)
    if (!check.ok) {
      return { ok: false, error: check.error, lockedOutUntil: check.lockedOutUntil }
    }
    const event = this.recentBlocked.find((e) => e.id === blockedEventId)
    if (!event || !event.path) {
      return { ok: false, error: 'not_found' }
    }

    this.rules = {
      ...this.rules,
      temporaryAllowlist: [
        ...this.rules.temporaryAllowlist.filter((a) => a.expiresAt > Date.now()),
        { path: event.path, expiresAt: Date.now() + ALLOWLIST_GRACE_MINUTES * 60_000 }
      ]
    }
    this.persistRules()

    void shell.openPath(event.path)
    return { ok: true }
  }

  private poll(): void {
    this.checkPauseExpiry()
    this.pollHeartbeat()
    void this.pollEvents()
  }

  private pollHeartbeat(): void {
    if (!this.rules.enabled) {
      this.setActivation('inactive')
      return
    }
    if (!existsSync(this.heartbeatPath)) {
      this.setActivation('failed')
      return
    }

    try {
      const heartbeat = JSON.parse(readFileSync(this.heartbeatPath, 'utf-8')) as {
        state: string
        updatedAt: number
      }
      const fresh = Date.now() - heartbeat.updatedAt < HEARTBEAT_FRESH_MS
      this.setActivation(fresh && heartbeat.state === 'active' ? 'active' : 'failed')
    } catch {
      // A torn write mid-read - leave activation as-is rather than flapping to 'failed'.
    }
  }

  private async pollEvents(): Promise<void> {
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
    const events: ProcessBlockedEvent[] = []
    for (const line of lines) {
      try {
        const parsed = JSON.parse(line) as Omit<ProcessBlockedEvent, 'id' | 'type'>
        events.push({ id: randomUUID(), type: 'process-blocked', ...parsed })
      } catch {
        // skip malformed line (e.g. a torn write) rather than losing the whole batch
      }
    }
    if (events.length === 0) return

    const healedPaths = await this.autoHealFromCatalog(events)

    for (const event of events) {
      this.recentBlocked = [event, ...this.recentBlocked].slice(0, RECENT_BLOCKED_LIMIT)
      this.logStore.append(event)
      this.logListeners.forEach((cb) => cb(event))
      // A path just auto-approved below needs no admin action - the UI already hides any blocked
      // event whose path is in allowedApplications (see ProcessControlPage.tsx/
      // BlockedNotificationBanner.tsx), so skipping the toast callback here just avoids it ever
      // flashing on screen in the first place.
      if (!event.path || !healedPaths.has(event.path.toLowerCase())) {
        this.blockedListeners.forEach((cb) => cb(event))
      }
    }
  }

  /** Auto-heals a just-blocked process without the admin re-clicking anything, but only when
   * BOTH: (1) an imported catalog entry (see ApprovedCatalogEntry/importApprovedCatalog())
   * previously vetted this publisher on another machine, AND (2) the Windows uninstall registry
   * *on this machine* independently confirms a program from that same publisher is genuinely
   * installed right now - the "Windows confirms real install" gate, not name-matching alone
   * (matching the blocked process's own display/file name against the catalog would be trivially
   * spoofable - nothing stops unrelated software choosing the same name). Only once both hold is
   * the live blocked file's own Authenticode signer checked against that publisher - that, not
   * either name, is what's actually trusted. Returns the set of paths that were auto-approved. */
  private async autoHealFromCatalog(events: ProcessBlockedEvent[]): Promise<Set<string>> {
    const healed = new Set<string>()
    if (this.rules.approvedCatalog.length === 0) return healed

    const catalogPublishers = new Set(
      this.rules.approvedCatalog.map((c) => (c.publisher ?? '').toLowerCase()).filter(Boolean)
    )
    if (catalogPublishers.size === 0) return healed

    const confirmedInstalledPublishers = new Set(
      applicationDb
        .listApplications()
        .map((a) => (a.publisher ?? '').toLowerCase())
        .filter(Boolean)
    )
    const trustedPublishers = new Set([...catalogPublishers].filter((p) => confirmedInstalledPublishers.has(p)))
    if (trustedPublishers.size === 0) return healed

    const existingAllowed = new Set(this.rules.allowedApplications.map((a) => a.path.toLowerCase()))
    const candidatePaths = [
      ...new Set(
        events
          .filter((e) => e.path && !existingAllowed.has(e.path.toLowerCase()))
          .map((e) => e.path as string)
      )
    ]
    if (candidatePaths.length === 0) return healed

    const identities = await getFileIdentities(candidatePaths)
    const toAllow: string[] = []
    for (const path of candidatePaths) {
      const identity = identities.get(path)
      if (
        identity?.signatureStatus === 'valid' &&
        identity.signerName &&
        trustedPublishers.has(identity.signerName.toLowerCase())
      ) {
        toAllow.push(path)
        healed.add(path.toLowerCase())
      }
    }
    if (toAllow.length > 0) {
      this.addAllowedApplications(toAllow)
    }
    return healed
  }
}
