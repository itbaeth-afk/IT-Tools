import { execFile } from 'child_process'
import type { AppSessionEvent } from '@shared/monitoring'
import { LogStore, createEventId } from './logStore'

// Polling a fresh PowerShell process is simple and dependency-free, but not cheap - this
// interval is an MVP tradeoff. The planned native client agent (see project roadmap) should
// replace this with a proper low-footprint hook instead of polling.
const POLL_INTERVAL_MS = 8_000

const FOREGROUND_WINDOW_SCRIPT = `
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type @"
using System;
using System.Runtime.InteropServices;
using System.Text;
public class AppForegroundWindow {
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern int GetWindowTextLength(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern int GetWindowText(IntPtr hWnd, StringBuilder text, int count);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint processId);
}
"@
$hwnd = [AppForegroundWindow]::GetForegroundWindow()
$len = [AppForegroundWindow]::GetWindowTextLength($hwnd)
$sb = New-Object System.Text.StringBuilder ($len + 1)
[AppForegroundWindow]::GetWindowText($hwnd, $sb, $sb.Capacity) | Out-Null
$procId = 0
[AppForegroundWindow]::GetWindowThreadProcessId($hwnd, [ref]$procId) | Out-Null
$proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
[PSCustomObject]@{ title = $sb.ToString(); processName = if ($proc) { $proc.ProcessName } else { "" } } | ConvertTo-Json -Compress
`

interface ForegroundWindowInfo {
  title: string
  processName: string
}

function getForegroundWindow(): Promise<ForegroundWindowInfo | null> {
  return new Promise((resolve) => {
    const env = { ...process.env }
    delete env.ELECTRON_RUN_AS_NODE
    execFile(
      'powershell.exe',
      ['-NoProfile', '-NonInteractive', '-Command', FOREGROUND_WINDOW_SCRIPT],
      { env, timeout: 5000 },
      (error, stdout) => {
        if (error) {
          resolve(null)
          return
        }
        try {
          const parsed = JSON.parse(stdout.trim())
          resolve({ title: parsed.title ?? '', processName: parsed.processName ?? 'unknown' })
        } catch {
          resolve(null)
        }
      }
    )
  })
}

export class AppUsageTracker {
  private logStore: LogStore
  private onEvent: (event: AppSessionEvent) => void
  private timer: ReturnType<typeof setInterval> | null = null
  private current: { appName: string; windowTitle: string; startedAt: number } | null = null

  constructor(logStore: LogStore, onEvent: (event: AppSessionEvent) => void) {
    this.logStore = logStore
    this.onEvent = onEvent
  }

  private closeCurrentSession(endedAt: number): void {
    if (!this.current) return
    const { appName, windowTitle, startedAt } = this.current
    if (endedAt <= startedAt) return
    const event: AppSessionEvent = {
      id: createEventId(),
      type: 'app-session',
      appName,
      windowTitle,
      startedAt,
      endedAt,
      durationMs: endedAt - startedAt
    }
    this.logStore.append(event)
    this.onEvent(event)
  }

  private async poll(): Promise<void> {
    const info = await getForegroundWindow()
    if (!info) return
    const appName = info.processName || 'unknown'
    const now = Date.now()

    if (!this.current) {
      this.current = { appName, windowTitle: info.title, startedAt: now }
      return
    }

    if (this.current.appName !== appName) {
      this.closeCurrentSession(now)
      this.current = { appName, windowTitle: info.title, startedAt: now }
    } else {
      // Keep the freshest window title for the still-active app (tab/document may have changed).
      this.current.windowTitle = info.title
    }
  }

  start(): void {
    this.timer = setInterval(() => {
      void this.poll()
    }, POLL_INTERVAL_MS)
    void this.poll()
  }

  stop(): void {
    if (this.timer) clearInterval(this.timer)
    this.closeCurrentSession(Date.now())
    this.current = null
  }
}
