import { app } from 'electron'
import { join } from 'path'
import { randomUUID } from 'crypto'
import Database from 'better-sqlite3'
import type { ApplicationComponent, ApprovedApplication, ApprovedComponent, SnapshotRecord } from '@shared/processControl'
import type { InstalledProgram } from '@shared/systemInfo'

// Per-user (userData, not ProgramData) - this is the dashboard's own richer record of what
// Application Snapshots have found over time. It is NOT the data Worker.cs enforces against:
// that stays the flat approvedApplications array mirrored into rules.json under ProgramData,
// since a LocalSystem service can't open a per-user SQLite file anyway (and per the performance
// requirement, it shouldn't be doing database queries per process-launch either). This file is
// the main process's private store, read only via processControlService.ts - the renderer never
// touches it directly, only through the existing processControl IPC methods.
function dbPath(): string {
  return join(app.getPath('userData'), 'application-control.sqlite')
}

let db: Database.Database | null = null

function getDb(): Database.Database {
  if (db) return db
  db = new Database(dbPath())
  db.pragma('journal_mode = WAL')
  migrate(db)
  return db
}

// PRAGMA user_version-driven migration, one step per schema version - a later phase adding
// ApplicationComponents/LearningSessions/etc. (see the doc this implements, sections 5/11/16)
// just adds another `if (version === N)` block here, never touching rows already committed.
function migrate(instance: Database.Database): void {
  const version = instance.pragma('user_version', { simple: true }) as number

  if (version < 1) {
    instance.exec(`
      CREATE TABLE IF NOT EXISTS Applications (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        version TEXT,
        publisher TEXT,
        installLocation TEXT,
        source TEXT NOT NULL,
        discoveredAt INTEGER NOT NULL,
        status TEXT NOT NULL
      );
      CREATE INDEX IF NOT EXISTS idx_applications_installLocation ON Applications(installLocation);

      CREATE TABLE IF NOT EXISTS Snapshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        takenAt INTEGER NOT NULL,
        applicationCount INTEGER NOT NULL
      );
    `)
    instance.pragma('user_version = 1')
  }

  if (version < 2) {
    instance.exec(`
      ALTER TABLE Applications ADD COLUMN componentsTruncated INTEGER NOT NULL DEFAULT 0;

      CREATE TABLE IF NOT EXISTS ApplicationComponents (
        id TEXT PRIMARY KEY,
        applicationId TEXT NOT NULL,
        filePath TEXT NOT NULL UNIQUE,
        sizeBytes INTEGER NOT NULL,
        mtimeTicks INTEGER NOT NULL,
        sha256 TEXT NOT NULL,
        signatureStatus TEXT NOT NULL,
        signerName TEXT,
        fileVersion TEXT,
        productName TEXT,
        discoveredAt INTEGER NOT NULL,
        status TEXT NOT NULL,
        -- Populated only while status = 'pending-review': the *candidate* fingerprint of the
        -- file as it currently is on disk. The main sizeBytes/mtimeTicks/sha256/signatureStatus/
        -- signerName columns above stay at the last *approved* fingerprint the whole time - that
        -- is what's mirrored into rules.json for Worker.cs to keep enforcing - until
        -- approveModifiedComponent() copies these pending columns over them.
        pendingSizeBytes INTEGER,
        pendingMtimeTicks INTEGER,
        pendingSha256 TEXT,
        pendingSignatureStatus TEXT,
        pendingSignerName TEXT
      );
      CREATE INDEX IF NOT EXISTS idx_components_applicationId ON ApplicationComponents(applicationId);
    `)
    instance.pragma('user_version = 2')
  }
}

function keyFor(p: Pick<InstalledProgram, 'name' | 'publisher'>): string {
  return `${p.name}|${p.publisher ?? ''}`
}

/** Upserts the current registry snapshot's findings, keyed by name+publisher so re-running a
 * snapshot updates existing rows (keeping their original discoveredAt) instead of duplicating
 * them. Entries without a usable installLocation are kept as 'pending-review' - see
 * ApprovedApplication - rather than dropped, per the doc's "don't silently discard" requirement. */
interface ApplicationRow {
  id: string
  name: string
  version: string | null
  publisher: string | null
  installLocation: string | null
  source: string
  discoveredAt: number
  status: string
  componentsTruncated: number
}

function toApprovedApplication(row: ApplicationRow): ApprovedApplication {
  return {
    id: row.id,
    name: row.name,
    version: row.version,
    publisher: row.publisher,
    installLocation: row.installLocation,
    source: 'registry',
    discoveredAt: row.discoveredAt,
    status: row.status as ApprovedApplication['status'],
    componentsTruncated: row.componentsTruncated === 1,
    // This module has no notion of an imported catalog or the excluded-applications list (those
    // are processControlService.ts's rules.approvedCatalog/excludedApprovedApplications) -
    // callers that need the real flags compute them from this application's (name, publisher)
    // and overwrite these; false is just this row's honest default.
    inCatalog: false,
    excluded: false
  }
}

export function upsertApplications(programs: InstalledProgram[]): ApprovedApplication[] {
  const instance = getDb()
  const now = Date.now()
  const existing = instance.prepare('SELECT * FROM Applications').all() as ApplicationRow[]
  const existingByKey = new Map(existing.map((row) => [keyFor(row), row]))

  const upsert = instance.prepare(`
    INSERT INTO Applications (id, name, version, publisher, installLocation, source, discoveredAt, status, componentsTruncated)
    VALUES (@id, @name, @version, @publisher, @installLocation, @source, @discoveredAt, @status, 0)
    ON CONFLICT(id) DO UPDATE SET
      version = excluded.version,
      publisher = excluded.publisher,
      installLocation = excluded.installLocation,
      status = excluded.status
  `)

  const result: ApprovedApplication[] = instance.transaction(() => {
    return programs.map((p): ApprovedApplication => {
      const prior = existingByKey.get(keyFor(p))
      const id = prior?.id ?? randomUUID()
      const discoveredAt = prior?.discoveredAt ?? now
      const status: ApprovedApplication['status'] = p.installLocation ? 'approved' : 'pending-review'
      upsert.run({
        id,
        name: p.name,
        version: p.version,
        publisher: p.publisher,
        installLocation: p.installLocation,
        source: 'registry',
        discoveredAt,
        status
      })
      return toApprovedApplication({
        id,
        name: p.name,
        version: p.version,
        publisher: p.publisher,
        installLocation: p.installLocation,
        source: 'registry',
        discoveredAt,
        status,
        componentsTruncated: prior?.componentsTruncated ?? 0
      })
    })
  })()

  return result
}

export function listApplications(): ApprovedApplication[] {
  const instance = getDb()
  const rows = instance.prepare('SELECT * FROM Applications ORDER BY name COLLATE NOCASE').all() as ApplicationRow[]
  return rows.map(toApprovedApplication)
}

export function setComponentsTruncated(applicationId: string, truncated: boolean): void {
  const instance = getDb()
  instance
    .prepare('UPDATE Applications SET componentsTruncated = ? WHERE id = ?')
    .run(truncated ? 1 : 0, applicationId)
}

interface ComponentRow {
  id: string
  applicationId: string
  filePath: string
  sizeBytes: number
  mtimeTicks: number
  sha256: string
  signatureStatus: string
  signerName: string | null
  fileVersion: string | null
  productName: string | null
  discoveredAt: number
  status: string
  pendingSizeBytes: number | null
  pendingMtimeTicks: number | null
  pendingSha256: string | null
  pendingSignatureStatus: string | null
  pendingSignerName: string | null
}

function toApplicationComponent(row: ComponentRow): ApplicationComponent {
  return {
    id: row.id,
    applicationId: row.applicationId,
    filePath: row.filePath,
    sizeBytes: row.sizeBytes,
    mtimeTicks: row.mtimeTicks,
    sha256: row.sha256,
    signatureStatus: row.signatureStatus as ApplicationComponent['signatureStatus'],
    signerName: row.signerName,
    fileVersion: row.fileVersion,
    productName: row.productName,
    discoveredAt: row.discoveredAt,
    status: row.status as ApplicationComponent['status'],
    pendingSignerName: row.pendingSignerName,
    pendingSignatureStatus: row.pendingSignatureStatus as ApplicationComponent['signatureStatus'] | null
  }
}

export function getComponentByPath(filePath: string): ApplicationComponent | null {
  const instance = getDb()
  const row = instance.prepare('SELECT * FROM ApplicationComponents WHERE filePath = ?').get(filePath) as
    | ComponentRow
    | undefined
  return row ? toApplicationComponent(row) : null
}

/** Every 'pending-review' component across all applications, most recently discovered first -
 * powers a single dashboard-wide review panel rather than making the UI query per-application. */
export function listPendingComponents(): ApplicationComponent[] {
  const instance = getDb()
  const rows = instance
    .prepare("SELECT * FROM ApplicationComponents WHERE status = 'pending-review' ORDER BY discoveredAt DESC")
    .all() as ComponentRow[]
  return rows.map(toApplicationComponent)
}

export function listComponentsForApplication(applicationId: string): ApplicationComponent[] {
  const instance = getDb()
  const rows = instance
    .prepare('SELECT * FROM ApplicationComponents WHERE applicationId = ? ORDER BY filePath')
    .all(applicationId) as ComponentRow[]
  return rows.map(toApplicationComponent)
}

/** Inserts a newly-discovered component, or records a fresh approval for one that previously
 * existed - always writes to the main (enforced) fingerprint columns, never the pending ones.
 * Used both for brand-new files and for the auto-approve update-policy path (see
 * processControlService.ts). */
export function upsertApprovedComponent(component: {
  applicationId: string
  filePath: string
  sizeBytes: number
  mtimeTicks: number
  sha256: string
  signatureStatus: ApplicationComponent['signatureStatus']
  signerName: string | null
  fileVersion: string | null
  productName: string | null
}): ApplicationComponent {
  const instance = getDb()
  const existing = instance.prepare('SELECT id, discoveredAt FROM ApplicationComponents WHERE filePath = ?').get(
    component.filePath
  ) as { id: string; discoveredAt: number } | undefined
  const id = existing?.id ?? randomUUID()
  const discoveredAt = existing?.discoveredAt ?? Date.now()

  instance
    .prepare(
      `
      INSERT INTO ApplicationComponents
        (id, applicationId, filePath, sizeBytes, mtimeTicks, sha256, signatureStatus, signerName, fileVersion, productName, discoveredAt, status,
         pendingSizeBytes, pendingMtimeTicks, pendingSha256, pendingSignatureStatus, pendingSignerName)
      VALUES (@id, @applicationId, @filePath, @sizeBytes, @mtimeTicks, @sha256, @signatureStatus, @signerName, @fileVersion, @productName, @discoveredAt, 'approved',
              NULL, NULL, NULL, NULL, NULL)
      ON CONFLICT(filePath) DO UPDATE SET
        sizeBytes = excluded.sizeBytes,
        mtimeTicks = excluded.mtimeTicks,
        sha256 = excluded.sha256,
        signatureStatus = excluded.signatureStatus,
        signerName = excluded.signerName,
        fileVersion = excluded.fileVersion,
        productName = excluded.productName,
        status = 'approved',
        pendingSizeBytes = NULL, pendingMtimeTicks = NULL, pendingSha256 = NULL,
        pendingSignatureStatus = NULL, pendingSignerName = NULL
    `
    )
    .run({ ...component, id, discoveredAt })

  return getComponentByPath(component.filePath) as ApplicationComponent
}

/** The file at this already-known path changed and didn't pass the auto-approve update policy
 * (signer mismatch/unsigned/invalid) - record the candidate fingerprint for the admin to review,
 * *without* touching the main enforced columns (see the schema comment in migrate()). */
export function markComponentPendingReview(
  filePath: string,
  candidate: {
    sizeBytes: number
    mtimeTicks: number
    sha256: string
    signatureStatus: ApplicationComponent['signatureStatus']
    signerName: string | null
  }
): void {
  const instance = getDb()
  instance
    .prepare(
      `
      UPDATE ApplicationComponents SET
        status = 'pending-review',
        pendingSizeBytes = @sizeBytes,
        pendingMtimeTicks = @mtimeTicks,
        pendingSha256 = @sha256,
        pendingSignatureStatus = @signatureStatus,
        pendingSignerName = @signerName
      WHERE filePath = @filePath
    `
    )
    .run({ ...candidate, filePath })
}

/** The admin looked at a 'pending-review' component's candidate signer info and decided to trust
 * it anyway - promotes the pending fingerprint to the enforced one and clears the pending columns. */
export function approveModifiedComponent(componentId: string): ApplicationComponent | null {
  const instance = getDb()
  const row = instance.prepare('SELECT * FROM ApplicationComponents WHERE id = ?').get(componentId) as
    | ComponentRow
    | undefined
  if (!row || row.pendingSizeBytes === null || row.pendingMtimeTicks === null || row.pendingSha256 === null) {
    return null
  }
  instance
    .prepare(
      `
      UPDATE ApplicationComponents SET
        sizeBytes = pendingSizeBytes,
        mtimeTicks = pendingMtimeTicks,
        sha256 = pendingSha256,
        signatureStatus = pendingSignatureStatus,
        signerName = pendingSignerName,
        status = 'approved',
        pendingSizeBytes = NULL, pendingMtimeTicks = NULL, pendingSha256 = NULL,
        pendingSignatureStatus = NULL, pendingSignerName = NULL
      WHERE id = ?
    `
    )
    .run(componentId)
  return getComponentByPath(row.filePath)
}

/** Flat {path, sizeBytes, mtimeTicks} for every 'approved' component across all applications -
 * this, not the richer ApplicationComponent, is what gets mirrored into rules.json for Worker.cs
 * (see ApprovedComponent). Deliberately excludes 'pending-review' rows: their main columns still
 * hold the last-approved fingerprint, which stays correct to keep enforcing as-is. */
export function listAllApprovedComponents(): ApprovedComponent[] {
  const instance = getDb()
  const rows = instance
    .prepare("SELECT filePath, sizeBytes, mtimeTicks FROM ApplicationComponents WHERE status = 'approved'")
    .all() as Array<{ filePath: string; sizeBytes: number; mtimeTicks: number }>
  return rows.map((row) => ({ path: row.filePath, sizeBytes: row.sizeBytes, mtimeTicks: row.mtimeTicks }))
}

export function recordSnapshot(applicationCount: number): void {
  const instance = getDb()
  instance
    .prepare('INSERT INTO Snapshots (takenAt, applicationCount) VALUES (?, ?)')
    .run(Date.now(), applicationCount)
}

export function listSnapshotHistory(): SnapshotRecord[] {
  const instance = getDb()
  return instance.prepare('SELECT * FROM Snapshots ORDER BY takenAt DESC').all() as SnapshotRecord[]
}
