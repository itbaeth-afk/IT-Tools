import { app, safeStorage } from 'electron'
import { randomBytes, randomUUID, createCipheriv, createDecipheriv } from 'crypto'
import { existsSync, mkdirSync, readFileSync, writeFileSync, appendFileSync, readdirSync, statSync, unlinkSync } from 'fs'
import { join } from 'path'
import type { LogEvent, RetentionSettings } from '@shared/monitoring'

const KEY_FILE = 'log-key.bin'
const LOGS_DIR = 'logs'
const ALGORITHM = 'aes-256-gcm'
const KEY_LENGTH_BYTES = 32

function dayFileName(date: Date): string {
  return `${date.toISOString().slice(0, 10)}.jsonl.enc`
}

function retentionCutoffMs(settings: RetentionSettings): number {
  const now = new Date()
  const cutoff = new Date(now)
  if (settings.unit === 'days') cutoff.setDate(cutoff.getDate() - settings.value)
  else if (settings.unit === 'months') cutoff.setMonth(cutoff.getMonth() - settings.value)
  else cutoff.setFullYear(cutoff.getFullYear() - settings.value)
  return cutoff.getTime()
}

export class LogStore {
  private logsDir: string
  private keyPath: string
  private key: Buffer | null = null

  constructor() {
    this.logsDir = join(app.getPath('userData'), LOGS_DIR)
    this.keyPath = join(app.getPath('userData'), KEY_FILE)
    if (!existsSync(this.logsDir)) mkdirSync(this.logsDir, { recursive: true })
  }

  private getKey(): Buffer {
    if (this.key) return this.key
    if (existsSync(this.keyPath)) {
      try {
        const raw = readFileSync(this.keyPath)
        const decoded = safeStorage.isEncryptionAvailable()
          ? safeStorage.decryptString(raw)
          : raw.toString('utf-8')
        const candidate = Buffer.from(decoded, 'hex')
        if (candidate.length === KEY_LENGTH_BYTES) {
          this.key = candidate
          return this.key
        }
      } catch {
        // fall through to regenerate - see comment below
      }
      // The stored key is missing, corrupted, or came from a different safeStorage backend
      // (e.g. DPAPI became unavailable/changed) and no longer decodes to a valid AES-256 key.
      // Regenerating keeps the app usable; existing encrypted log files just become unreadable
      // rather than crashing every write attempt indefinitely.
    }
    const generated = randomBytes(KEY_LENGTH_BYTES)
    const encoded = safeStorage.isEncryptionAvailable()
      ? safeStorage.encryptString(generated.toString('hex'))
      : Buffer.from(generated.toString('hex'), 'utf-8')
    writeFileSync(this.keyPath, encoded)
    this.key = generated
    return this.key
  }

  private encryptLine(event: LogEvent): string {
    const iv = randomBytes(12)
    const cipher = createCipheriv(ALGORITHM, this.getKey(), iv)
    const plaintext = Buffer.from(JSON.stringify(event), 'utf-8')
    const ciphertext = Buffer.concat([cipher.update(plaintext), cipher.final()])
    const authTag = cipher.getAuthTag()
    return Buffer.concat([iv, authTag, ciphertext]).toString('base64')
  }

  private decryptLine(line: string): LogEvent | null {
    try {
      const buffer = Buffer.from(line, 'base64')
      const iv = buffer.subarray(0, 12)
      const authTag = buffer.subarray(12, 28)
      const ciphertext = buffer.subarray(28)
      const decipher = createDecipheriv(ALGORITHM, this.getKey(), iv)
      decipher.setAuthTag(authTag)
      const plaintext = Buffer.concat([decipher.update(ciphertext), decipher.final()])
      return JSON.parse(plaintext.toString('utf-8'))
    } catch {
      return null
    }
  }

  append(event: LogEvent): void {
    const filePath = join(this.logsDir, dayFileName(new Date(eventTimestamp(event))))
    appendFileSync(filePath, this.encryptLine(event) + '\n')
  }

  private readDayFile(fileName: string): LogEvent[] {
    const filePath = join(this.logsDir, fileName)
    if (!existsSync(filePath)) return []
    const lines = readFileSync(filePath, 'utf-8').split('\n').filter(Boolean)
    return lines.map((line) => this.decryptLine(line)).filter((e): e is LogEvent => e !== null)
  }

  private dayFiles(): string[] {
    if (!existsSync(this.logsDir)) return []
    return readdirSync(this.logsDir).filter((f) => f.endsWith('.jsonl.enc'))
  }

  getRecentEvents(limit = 50): LogEvent[] {
    const files = this.dayFiles().sort().reverse()
    const events: LogEvent[] = []
    for (const file of files) {
      events.push(...this.readDayFile(file))
      if (events.length >= limit) break
    }
    return events
      .sort((a, b) => eventTimestamp(b) - eventTimestamp(a))
      .slice(0, limit)
  }

  getEventsSince(sinceMs: number): LogEvent[] {
    const files = this.dayFiles().sort().reverse()
    const events: LogEvent[] = []
    for (const file of files) {
      const dayEvents = this.readDayFile(file)
      events.push(...dayEvents.filter((e) => eventTimestamp(e) >= sinceMs))
      const oldestInFile = Math.min(...dayEvents.map(eventTimestamp), Infinity)
      if (oldestInFile < sinceMs) break
    }
    return events.sort((a, b) => eventTimestamp(a) - eventTimestamp(b))
  }

  getEventsInRange(startMs: number, endMs: number): LogEvent[] {
    const files = this.dayFiles().filter((file) => {
      const dateStr = file.slice(0, 10)
      const dayStart = new Date(`${dateStr}T00:00:00.000Z`).getTime()
      const dayEnd = new Date(`${dateStr}T23:59:59.999Z`).getTime()
      return dayEnd >= startMs && dayStart <= endMs
    })
    const events: LogEvent[] = []
    for (const file of files) {
      events.push(
        ...this.readDayFile(file).filter((e) => {
          const ts = eventTimestamp(e)
          return ts >= startMs && ts <= endMs
        })
      )
    }
    return events.sort((a, b) => eventTimestamp(b) - eventTimestamp(a))
  }

  pruneOlderThan(settings: RetentionSettings): void {
    const cutoff = retentionCutoffMs(settings)
    for (const file of this.dayFiles()) {
      const dateStr = file.slice(0, 10)
      const fileDate = new Date(`${dateStr}T23:59:59.999Z`).getTime()
      if (fileDate < cutoff) {
        unlinkSync(join(this.logsDir, file))
      }
    }
  }

  getStorageInfo(): { totalBytes: number; fileCount: number } {
    const files = this.dayFiles()
    let totalBytes = 0
    for (const file of files) {
      totalBytes += statSync(join(this.logsDir, file)).size
    }
    return { totalBytes, fileCount: files.length }
  }

  clearAll(): void {
    for (const file of this.dayFiles()) {
      unlinkSync(join(this.logsDir, file))
    }
  }
}

function eventTimestamp(event: LogEvent): number {
  return event.type === 'app-session' ? event.endedAt : event.timestamp
}

export function createEventId(): string {
  return randomUUID()
}
