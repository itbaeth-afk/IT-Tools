import { execFile } from 'child_process'
import type { LearningSessionStatus } from '@shared/processControl'

const POLL_INTERVAL_MS = 1_000

// Deliberately Get-CimInstance Win32_Process (a normal, unprivileged WMI class enumeration - the
// same one Task Manager itself reads), not Win32_ProcessStartTrace (the ETW trace provider
// Worker.cs uses, which needs Administrator/SYSTEM just to *subscribe* to - see Worker.cs's own
// comment on that). A ~1s poll is precise enough for an admin-attended, temporary Learning Mode
// session - this deliberately does not need any new elevated capability.
const PROCESS_TREE_SCRIPT = `
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$procs = @(Get-CimInstance Win32_Process | Select-Object ProcessId, ParentProcessId, ExecutablePath)
ConvertTo-Json -InputObject $procs -Compress
`

interface ProcRow {
  ProcessId: number
  ParentProcessId: number
  ExecutablePath: string | null
}

function queryProcessTree(): Promise<ProcRow[]> {
  return new Promise((resolve) => {
    const env = { ...process.env }
    delete env.ELECTRON_RUN_AS_NODE
    execFile(
      'powershell.exe',
      ['-NoProfile', '-NonInteractive', '-Command', PROCESS_TREE_SCRIPT],
      { env, timeout: 15000, maxBuffer: 8 * 1024 * 1024 },
      (error, stdout) => {
        if (error) {
          resolve([])
          return
        }
        try {
          const parsed = JSON.parse(stdout.trim())
          resolve(Array.isArray(parsed) ? parsed : [parsed])
        } catch {
          resolve([])
        }
      }
    )
  })
}

/** One Learning Mode session: watches for the target exe (once the admin launches it) and any
 * descendant process it spawns, collecting distinct executable paths for the admin to review and
 * selectively approve into allowedApplications (see processControlService.ts's
 * approveLearnedComponents()) - purely a discovery aid, grants no trust on its own. */
export class LearningModeSession {
  private active = false
  private targetExePath: string | null = null
  private startedAt: number | null = null
  private discovered = new Set<string>()
  private pollTimer: ReturnType<typeof setInterval> | null = null
  private updateListeners: Array<(status: LearningSessionStatus) => void> = []

  onUpdate(cb: (status: LearningSessionStatus) => void): () => void {
    this.updateListeners.push(cb)
    return () => {
      this.updateListeners = this.updateListeners.filter((l) => l !== cb)
    }
  }

  private emitUpdate(): void {
    const status = this.getStatus()
    this.updateListeners.forEach((cb) => cb(status))
  }

  getStatus(): LearningSessionStatus {
    return {
      active: this.active,
      targetExePath: this.targetExePath,
      startedAt: this.startedAt,
      discoveredPaths: Array.from(this.discovered)
    }
  }

  start(targetExePath: string): LearningSessionStatus {
    this.active = true
    this.targetExePath = targetExePath
    this.startedAt = Date.now()
    this.discovered = new Set([targetExePath])
    this.pollTimer = setInterval(() => void this.poll(), POLL_INTERVAL_MS)
    void this.poll()
    return this.getStatus()
  }

  stop(): LearningSessionStatus {
    if (this.pollTimer) clearInterval(this.pollTimer)
    this.pollTimer = null
    this.active = false
    return this.getStatus()
  }

  private async poll(): Promise<void> {
    if (!this.active || !this.targetExePath) return
    const procs = await queryProcessTree()
    const byPid = new Map(procs.map((p) => [p.ProcessId, p]))
    const target = this.targetExePath.toLowerCase()

    const rootPids = procs
      .filter((p) => p.ExecutablePath && p.ExecutablePath.toLowerCase() === target)
      .map((p) => p.ProcessId)
    if (rootPids.length === 0) return // target hasn't been launched (yet) this poll tick

    const visited = new Set<number>()
    const queue = [...rootPids]
    let changed = false
    while (queue.length > 0) {
      const pid = queue.shift() as number
      if (visited.has(pid)) continue
      visited.add(pid)
      const proc = byPid.get(pid)
      if (proc?.ExecutablePath && !this.discovered.has(proc.ExecutablePath)) {
        this.discovered.add(proc.ExecutablePath)
        changed = true
      }
      for (const child of procs) {
        if (child.ParentProcessId === pid && !visited.has(child.ProcessId)) {
          queue.push(child.ProcessId)
        }
      }
    }
    if (changed) this.emitUpdate()
  }
}
