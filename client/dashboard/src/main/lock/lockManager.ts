import { app, safeStorage } from 'electron'
import { randomBytes, randomInt, scryptSync, timingSafeEqual } from 'crypto'
import { readFileSync, writeFileSync, existsSync } from 'fs'
import { join } from 'path'
import { uptime } from 'os'

export type LockStateValue = 'locked' | 'unlocked'

export interface LockStatus {
  hasPassword: boolean
  hasRecoveryCode: boolean
  state: LockStateValue
  pauseOptionId?: string
  unlockExpiresAt: number | null
  lockedOutUntil: number | null
}

export interface PasswordCheckResult {
  ok: boolean
  error?: 'invalid_password' | 'locked_out' | 'too_short'
  lockedOutUntil?: number
}

export interface RecoveryResetResult {
  ok: boolean
  error?: 'invalid_code' | 'locked_out' | 'too_short'
  lockedOutUntil?: number
  newRecoveryCode?: string
}

export interface RecoveryCodeResult {
  ok: boolean
  error?: 'invalid_password' | 'locked_out' | 'too_short'
  lockedOutUntil?: number
  code?: string
}

interface PersistedState {
  passwordHash: string | null
  passwordSalt: string | null
  recovery: {
    codeHash: string | null
    codeSalt: string | null
  }
  lock: {
    state: LockStateValue
    pauseOptionId?: string
    unlockExpiresAt: number | null // epoch ms; null with pauseOptionId 'restart' means until-restart
    unlockBootTimeAtGrant: number | null
  }
  security: {
    failedAttempts: number
    lockedOutUntil: number | null
  }
  clockGuard: {
    lastWallClockMs: number
    lastMonotonicNs: string
  }
  processControlNag: {
    snoozeUntil: number | null
  }
}

const STATE_FILE = 'lock-state.bin'
// Tolerates normal clock drift/NTP adjustments; a rollback larger than this is treated as tampering.
const CLOCK_ROLLBACK_TOLERANCE_MS = 60_000
const BOOT_TIME_TOLERANCE_MS = 5_000

// Escalating lockout: below the threshold a wrong password just fails normally; from the
// threshold on, each additional block of attempts moves to the next (longer) tier.
const LOCKOUT_THRESHOLD = 5
const LOCKOUT_TIER_SIZE = 5
const LOCKOUT_TIERS_MS = [30_000, 120_000, 300_000, 900_000]

// While Process Control is enabled the nag never fires at all (see shouldShowProcessControlNag's
// caller). While it's disabled, "don't show again" snoozes it for a rolling 24h window rather
// than forever, so the admin gets reminded again even if they leave it off long-term.
const NAG_SNOOZE_MS = 24 * 60 * 60 * 1000

// Crockford-ish alphabet with ambiguous characters (0/O, 1/I/L) removed so a code copied onto
// paper or read aloud can't be misread. 5 groups of 4 -> log2(32)*20 = 100 bits of entropy.
const RECOVERY_CODE_ALPHABET = '23456789ABCDEFGHJKLMNPQRSTUVWXYZ'
const RECOVERY_CODE_GROUPS = 5
const RECOVERY_CODE_GROUP_LENGTH = 4

function currentBootTimeMs(): number {
  return Date.now() - uptime() * 1000
}

function defaultState(): PersistedState {
  return {
    passwordHash: null,
    passwordSalt: null,
    recovery: {
      codeHash: null,
      codeSalt: null
    },
    lock: {
      state: 'locked',
      unlockExpiresAt: null,
      unlockBootTimeAtGrant: null
    },
    security: {
      failedAttempts: 0,
      lockedOutUntil: null
    },
    clockGuard: {
      lastWallClockMs: Date.now(),
      lastMonotonicNs: process.hrtime.bigint().toString()
    },
    processControlNag: {
      snoozeUntil: null
    }
  }
}

function hashPassword(password: string, salt: string): string {
  return scryptSync(password, salt, 64).toString('hex')
}

function generateRecoveryCode(): string {
  const groups: string[] = []
  for (let g = 0; g < RECOVERY_CODE_GROUPS; g++) {
    let group = ''
    for (let i = 0; i < RECOVERY_CODE_GROUP_LENGTH; i++) {
      group += RECOVERY_CODE_ALPHABET[randomInt(RECOVERY_CODE_ALPHABET.length)]
    }
    groups.push(group)
  }
  return groups.join('-')
}

// Forgiving of case, whitespace, and missing/extra dashes - both at generation time (before
// hashing) and at verify time (before comparing), so "typed by hand" and "pasted from the
// downloaded file" always match regardless of formatting.
function normalizeRecoveryCode(code: string): string {
  return code.trim().toUpperCase().replace(/[\s-]+/g, '')
}

export class LockManager {
  private statePath: string
  private state: PersistedState
  // Set only by a successful setInitialPassword()/resetPasswordWithRecoveryCode() and consumed by
  // the next finishSetup(), so finishSetup() can't be called on its own to unlock without a
  // password. In memory only: after a restart in between, the admin just logs in normally.
  private setupUnlockPending = false
  private listeners: Array<(status: LockStatus) => void> = []

  constructor() {
    this.statePath = join(app.getPath('userData'), STATE_FILE)
    this.state = this.load()
    // Skip the tamper-guard's unconditional persist() if we couldn't actually read the real
    // file - committing defaultState() to disk here would permanently destroy the real
    // password/recovery-code data underneath a transient read failure instead of just this
    // one in-memory instance falling back gracefully.
    if (!this.loadFailedToDecryptExistingFile) {
      this.detectClockTamper()
    }
  }

  // Set when an existing state file couldn't be decrypted/parsed (as opposed to simply not
  // existing yet) - see the constructor's guard on detectClockTamper()/persist() below. This
  // used to be a real bug: if safeStorage wasn't ready yet (see the CLI-flag fix in
  // src/main/index.ts), decryption would throw here, silently fall back to defaultState(), and
  // then get unconditionally persisted by detectClockTamper() - permanently overwriting the
  // real password/recovery-code data with a blank state. Guarding against that is why this flag
  // exists.
  private loadFailedToDecryptExistingFile = false

  private load(): PersistedState {
    if (!existsSync(this.statePath)) return defaultState()
    try {
      const raw = readFileSync(this.statePath)
      const json =
        safeStorage.isEncryptionAvailable() && raw.length > 0
          ? safeStorage.decryptString(raw)
          : raw.toString('utf-8')
      return { ...defaultState(), ...JSON.parse(json) }
    } catch {
      this.loadFailedToDecryptExistingFile = true
      return defaultState()
    }
  }

  private persist(): void {
    const json = JSON.stringify(this.state)
    const buffer = safeStorage.isEncryptionAvailable()
      ? safeStorage.encryptString(json)
      : Buffer.from(json, 'utf-8')
    writeFileSync(this.statePath, buffer)
  }

  private detectClockTamper(): void {
    const now = Date.now()
    const { lastWallClockMs, lastMonotonicNs } = this.state.clockGuard
    const monotonicElapsedMs = Number(process.hrtime.bigint() - BigInt(lastMonotonicNs)) / 1_000_000
    const expectedWallClock = lastWallClockMs + monotonicElapsedMs
    if (expectedWallClock - now > CLOCK_ROLLBACK_TOLERANCE_MS) {
      // System clock moved backwards further than normal drift accounts for - assume
      // an attempt to dodge an active timed unlock and force back to locked.
      this.state.lock = {
        state: 'locked',
        unlockExpiresAt: null,
        unlockBootTimeAtGrant: null
      }
    }
    this.state.clockGuard = {
      lastWallClockMs: now,
      lastMonotonicNs: process.hrtime.bigint().toString()
    }
    this.persist()
  }

  private resolveEffectiveLock(): void {
    const { lock } = this.state
    if (lock.state !== 'unlocked') return

    if (lock.pauseOptionId === 'restart') {
      if (
        lock.unlockBootTimeAtGrant !== null &&
        Math.abs(currentBootTimeMs() - lock.unlockBootTimeAtGrant) > BOOT_TIME_TOLERANCE_MS
      ) {
        this.forceLock()
      }
      return
    }

    if (lock.unlockExpiresAt !== null && Date.now() >= lock.unlockExpiresAt) {
      this.forceLock()
    }
  }

  private forceLock(): void {
    this.state.lock = {
      state: 'locked',
      unlockExpiresAt: null,
      unlockBootTimeAtGrant: null
    }
    this.persist()
    this.emitStatus()
  }

  private emitStatus(): void {
    const status = this.toStatus()
    this.listeners.forEach((cb) => cb(status))
  }

  private toStatus(): LockStatus {
    return {
      hasPassword: this.state.passwordHash !== null,
      hasRecoveryCode: this.state.recovery.codeHash !== null,
      state: this.state.lock.state,
      pauseOptionId: this.state.lock.pauseOptionId,
      unlockExpiresAt: this.state.lock.unlockExpiresAt,
      lockedOutUntil: this.currentLockout()
    }
  }

  private currentLockout(): number | null {
    const until = this.state.security.lockedOutUntil
    if (until !== null && Date.now() >= until) return null
    return until
  }

  onStatusChanged(cb: (status: LockStatus) => void): () => void {
    this.listeners.push(cb)
    return () => {
      this.listeners = this.listeners.filter((l) => l !== cb)
    }
  }

  getStatus(): LockStatus {
    this.detectClockTamper()
    this.resolveEffectiveLock()
    return this.toStatus()
  }

  // Deliberately stays 'locked' (hasPassword is now true, but state is untouched) - unlocking
  // happens only via finishSetup(), once the admin has actually seen/saved the recovery code.
  // This used to flip straight to 'unlocked' here, which raced with LockScreen's own "now show
  // the recovery code" step: the status-changed broadcast this triggers reaches App.tsx (which
  // swaps away from LockScreen the instant state isn't 'locked') before or around the same time
  // as the setup form's own promise resolves, so the recovery code screen never got a chance to
  // render - a real bug, not just a hypothetical race.
  setInitialPassword(password: string): { ok: boolean; error?: string; recoveryCode?: string } {
    if (this.state.passwordHash !== null) {
      return { ok: false, error: 'already_set' }
    }
    if (password.length < 6) {
      return { ok: false, error: 'too_short' }
    }
    const salt = randomBytes(16).toString('hex')
    this.state.passwordHash = hashPassword(password, salt)
    this.state.passwordSalt = salt
    const recoveryCode = this.setRecoveryCode()
    this.setupUnlockPending = true
    this.persist()
    this.emitStatus()
    return { ok: true, recoveryCode }
  }

  /** Called once the admin has acknowledged the recovery code shown right after
   * setInitialPassword()/resetPasswordWithRecoveryCode() - only then does the dashboard actually
   * unlock. No password re-check needed here: the caller just proved themselves by either
   * setting the password or authenticating with a recovery code moments earlier - and that is
   * the only time it unlocks (see setupUnlockPending). */
  finishSetup(): LockStatus {
    if (!this.setupUnlockPending) return this.toStatus()
    this.setupUnlockPending = false
    this.state.lock = { state: 'unlocked', unlockExpiresAt: null, unlockBootTimeAtGrant: null }
    this.persist()
    this.emitStatus()
    return this.toStatus()
  }

  /** Generates, hashes, and persists a fresh recovery code, returning the one-time plaintext.
   * Only the hash is ever kept - callers must show this return value to the admin immediately,
   * since it can never be recovered again afterward. */
  private setRecoveryCode(): string {
    const code = generateRecoveryCode()
    const salt = randomBytes(16).toString('hex')
    this.state.recovery = { codeHash: hashPassword(normalizeRecoveryCode(code), salt), codeSalt: salt }
    return code
  }

  changePassword(currentPassword: string, newPassword: string): PasswordCheckResult {
    const check = this.attemptVerifyPassword(currentPassword)
    if (!check.ok) return check
    if (newPassword.length < 6) {
      return { ok: false, error: 'too_short' }
    }
    const salt = randomBytes(16).toString('hex')
    this.state.passwordHash = hashPassword(newPassword, salt)
    this.state.passwordSalt = salt
    this.persist()
    return { ok: true }
  }

  private verifyPasswordRaw(password: string): boolean {
    if (!this.state.passwordHash || !this.state.passwordSalt) return false
    const attempt = hashPassword(password, this.state.passwordSalt)
    const stored = Buffer.from(this.state.passwordHash, 'hex')
    const given = Buffer.from(attempt, 'hex')
    return stored.length === given.length && timingSafeEqual(stored, given)
  }

  /** @deprecated use attemptVerifyPassword so brute-force lockout applies - kept only where the
   * caller already went through attemptVerifyPassword and needs a cheap re-check. */
  verifyPassword(password: string): boolean {
    return this.verifyPasswordRaw(password)
  }

  private lockoutDurationMs(failedAttempts: number): number {
    if (failedAttempts < LOCKOUT_THRESHOLD) return 0
    const tierIndex = Math.floor((failedAttempts - LOCKOUT_THRESHOLD) / LOCKOUT_TIER_SIZE)
    return LOCKOUT_TIERS_MS[Math.min(tierIndex, LOCKOUT_TIERS_MS.length - 1)]
  }

  /** Shared brute-force bookkeeping for both the password and the recovery-code check - a wrong
   * guess at either one counts toward the same lockout, since both are ways to authenticate as
   * the admin. */
  private recordAttemptResult(success: boolean): PasswordCheckResult {
    if (success) {
      this.state.security = { failedAttempts: 0, lockedOutUntil: null }
      this.persist()
      return { ok: true }
    }
    const failedAttempts = this.state.security.failedAttempts + 1
    const duration = this.lockoutDurationMs(failedAttempts)
    const newLockedOutUntil = duration > 0 ? Date.now() + duration : null
    this.state.security = { failedAttempts, lockedOutUntil: newLockedOutUntil }
    this.persist()
    if (newLockedOutUntil !== null) {
      return { ok: false, error: 'locked_out', lockedOutUntil: newLockedOutUntil }
    }
    return { ok: false, error: 'invalid_password' }
  }

  /** Every user-facing password check should go through here, not verifyPasswordRaw directly,
   * so repeated guesses anywhere (lock screen, change-password, process-control override) count
   * toward the same brute-force lockout. */
  attemptVerifyPassword(password: string): PasswordCheckResult {
    const lockedOutUntil = this.currentLockout()
    if (lockedOutUntil !== null) {
      return { ok: false, error: 'locked_out', lockedOutUntil }
    }
    return this.recordAttemptResult(this.verifyPasswordRaw(password))
  }

  private verifyRecoveryCodeRaw(code: string): boolean {
    if (!this.state.recovery.codeHash || !this.state.recovery.codeSalt) return false
    const attempt = hashPassword(normalizeRecoveryCode(code), this.state.recovery.codeSalt)
    const stored = Buffer.from(this.state.recovery.codeHash, 'hex')
    const given = Buffer.from(attempt, 'hex')
    return stored.length === given.length && timingSafeEqual(stored, given)
  }

  /** Same brute-force lockout as attemptVerifyPassword - a recovery code is just another way to
   * prove you're the admin, so guessing at it is gated identically. */
  attemptVerifyRecoveryCode(code: string): PasswordCheckResult {
    const lockedOutUntil = this.currentLockout()
    if (lockedOutUntil !== null) {
      return { ok: false, error: 'locked_out', lockedOutUntil }
    }
    return this.recordAttemptResult(this.verifyRecoveryCodeRaw(code))
  }

  /** Consumes the recovery code (single-use, like a 2FA backup code): on success, sets the new
   * password and immediately rotates in a fresh recovery code, returned once for the admin to
   * save again - the old code can never be reused afterward. */
  resetPasswordWithRecoveryCode(code: string, newPassword: string): RecoveryResetResult {
    const check = this.attemptVerifyRecoveryCode(code)
    if (!check.ok) {
      return {
        ok: false,
        error: check.error === 'invalid_password' ? 'invalid_code' : check.error,
        lockedOutUntil: check.lockedOutUntil
      }
    }
    if (newPassword.length < 6) {
      return { ok: false, error: 'too_short' }
    }
    const salt = randomBytes(16).toString('hex')
    this.state.passwordHash = hashPassword(newPassword, salt)
    this.state.passwordSalt = salt
    const newRecoveryCode = this.setRecoveryCode()
    // Stays 'locked' until finishSetup() - same reasoning as setInitialPassword() above.
    this.setupUnlockPending = true
    this.persist()
    this.emitStatus()
    return { ok: true, newRecoveryCode }
  }

  /** Lets an admin who still knows their password regenerate the recovery code on demand (e.g.
   * they lost the saved copy) without having to wait for an actual lockout. */
  regenerateRecoveryCode(currentPassword: string): RecoveryCodeResult {
    const check = this.attemptVerifyPassword(currentPassword)
    if (!check.ok) {
      return { ok: false, error: check.error, lockedOutUntil: check.lockedOutUntil }
    }
    const code = this.setRecoveryCode()
    this.persist()
    return { ok: true, code }
  }

  // Unlocking grants no grace period - any close/minimize/idle-timeout re-locks immediately
  // (see handleWindowHiddenToTray()). This used to accept a pauseOptionId that skipped re-
  // locking for a chosen duration, but "pause" now means something else entirely (temporarily
  // disabling Process Control - see ProcessControlService.pause()), not skipping the dashboard's
  // own re-lock. The pauseOptionId/unlockExpiresAt/unlockBootTimeAtGrant fields on PersistedState
  // are dormant leftovers of the old design - nothing sets them anymore, so
  // handleWindowHiddenToTray()'s hasActivePause check below always evaluates false now.
  unlock(password: string): { ok: boolean; error?: string; status?: LockStatus; lockedOutUntil?: number } {
    const check = this.attemptVerifyPassword(password)
    if (!check.ok) {
      return { ok: false, error: check.error, lockedOutUntil: check.lockedOutUntil }
    }
    this.state.lock = { state: 'unlocked', unlockExpiresAt: null, unlockBootTimeAtGrant: null }
    this.persist()
    this.emitStatus()
    return { ok: true, status: this.toStatus() }
  }

  lockNow(): LockStatus {
    this.forceLock()
    return this.toStatus()
  }

  handleWindowHiddenToTray(): void {
    this.getStatus() // resolve any expiry/tamper first
    const hasActivePause = this.state.lock.state === 'unlocked' && !!this.state.lock.pauseOptionId
    if (hasActivePause) return // explicit pause in effect - leave as-is until it expires
    this.forceLock()
  }

  /** Whether closing/logging out while Process Control is disabled should still nag the admin,
   * or whether they've already snoozed it within the last 24h (see NAG_SNOOZE_MS). */
  shouldShowProcessControlNag(): boolean {
    const until = this.state.processControlNag.snoozeUntil
    return until === null || Date.now() >= until
  }

  dismissProcessControlNag(): void {
    this.state.processControlNag = { snoozeUntil: Date.now() + NAG_SNOOZE_MS }
    this.persist()
  }
}
