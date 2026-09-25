import { app } from 'electron'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'fs'
import { join } from 'path'
import type { AssetSyncClient } from './assetSyncClient'
import { getAssetSystemInfo } from './assetInfoService'
import type { AssetSubmitData } from '@shared/assetSync'

// See CLAUDE.md "Endpoint Smart Guard: single unified program" -- keeps Asset.last_sync (the
// Dashboard's "ไม่อัปเดตข้อมูลเกิน 60 วัน" warning) fresh automatically for an already-registered
// machine, once per day, checked only when this app starts (never a background interval/poll
// loop of its own -- same "no continuous beaconing" reasoning that put the persistent connection
// in this app instead of process-control-service in the first place). Explicit user decision:
// this lives in Endpoint Smart Guard only, not the legacy PowerShell collector -- this app
// already runs continuously in the background (Process Control/USB Control need it to), so
// "checked at every app start" is a good proxy for "once a day while the machine is genuinely in
// use," where the old collector (launched deliberately, rarely reopened once a machine is set up)
// was the actual reason a registered machine could go stale for months in the first place.
//
// Only ever re-submits a machine that's already registered (a real owner already on file) -- a
// never-registered machine has nothing safe to auto-fill (department/branch/email need a human
// pick the first time) and is left entirely to System Info's existing manual flow.

const DUE_INTERVAL_MS = 24 * 60 * 60 * 1000

interface DailySyncState {
  lastSuccessAt: number
}

function statePath(): string {
  const dir = app.getPath('userData')
  if (!existsSync(dir)) mkdirSync(dir, { recursive: true })
  return join(dir, 'asset-sync-state.json')
}

function readLastSuccess(): number {
  try {
    const json = JSON.parse(readFileSync(statePath(), 'utf-8')) as Partial<DailySyncState>
    return typeof json.lastSuccessAt === 'number' ? json.lastSuccessAt : 0
  } catch {
    // Missing or corrupted -- treat as "never synced," so this always attempts on the very
    // first app start rather than waiting silently.
    return 0
  }
}

function writeLastSuccess(at: number): void {
  try {
    writeFileSync(statePath(), JSON.stringify({ lastSuccessAt: at } satisfies DailySyncState))
  } catch {
    // Best-effort -- a failed write just means the next app start attempts again, which is safe
    // (an extra sync a day early is harmless; the server just overwrites the same row).
  }
}

export async function runDailyAssetSyncIfDue(client: AssetSyncClient): Promise<void> {
  if (Date.now() - readLastSuccess() < DUE_INTERVAL_MS) return

  const info = await getAssetSystemInfo()
  if (!info || !info.SerialNumber) return

  const existing = await client.getAsset(info.SerialNumber)
  if (!existing.ok || !existing.asset || !existing.asset.User) {
    // No record yet, or a stock/no-owner asset -- nothing here that's safe to silently
    // resubmit; the human-driven System Info flow is what registers it the first time.
    return
  }

  const { CurrentUser: _currentUser, DetectedAssetType: _detectedType, ...hardware } = info
  const data: AssetSubmitData = {
    ...hardware,
    User: existing.asset.User,
    Department: existing.asset.Department,
    Branch: existing.asset.Branch,
    Email: existing.asset.Email,
    Phone: existing.asset.Phone,
    TelegramChatId: existing.asset.TelegramChatId,
    Antivirus: existing.asset.Antivirus,
    AVExpireDate: existing.asset.AVExpireDate,
    StockOnly: false,
    // Never applied server-side for a resubmit of an already-registered asset (see legacy.py's
    // _submit() -- AssetType is only ever honored for a brand-new row) -- sent empty on purpose,
    // this path must never be able to change an admin-set asset type.
    AssetType: ''
  }

  const result = await client.submit(data)
  if (result.ok) writeLastSuccess(Date.now())
}
