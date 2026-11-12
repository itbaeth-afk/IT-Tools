import type { EndpointBridgeConfigService } from '../endpointBridge/endpointBridgeConfig'
import { readRustDeskId } from '../remoteSupport/remoteSupport'
import { isServerAuthentic } from './serverAuth'
import type { AssetSyncOptions, AssetSubmitData, ExecResult, ExistingAssetRecord } from '@shared/assetSync'

// Talks to the same central backend's Apps Script-compatible `/exec` endpoint the PowerShell
// collector always has -- see CLAUDE.md "Endpoint Smart Guard: single unified program" and
// platform/backend/app/routers/legacy.py. Reuses the exact same `?token=` static-secret model
// (Phase A auth, see CLAUDE.md "Authentication model") rather than a per-user login: this app's
// entry gate is its own local admin password (LockScreen), not a backend account, so there is no
// Bearer token to send here. Security against a fake/tampered server comes from
// isServerAuthentic() (RSA signature check) instead of a human credential.

const SUBMIT_TIMEOUT_MS = 15_000

export class AssetSyncClient {
  private config: EndpointBridgeConfigService
  // Cached per apiBaseUrl so a normal page load (options + existing-asset lookup, two calls)
  // doesn't pay the RSA round-trip twice -- re-verified whenever the configured URL changes,
  // same "check once per session/URL, not once per request" cadence as ITAssetSync.ps1's
  // Ensure-LoggedIn calling Test-ServerAuthentic once, not before every single /exec call.
  private verifiedForUrl: string | null = null

  constructor(config: EndpointBridgeConfigService) {
    this.config = config
    this.config.onChanged(() => {
      this.verifiedForUrl = null
    })
  }

  private async ensureAuthentic(apiBaseUrl: string): Promise<boolean> {
    if (this.verifiedForUrl === apiBaseUrl) return true
    const ok = await isServerAuthentic(apiBaseUrl)
    if (ok) this.verifiedForUrl = apiBaseUrl
    return ok
  }

  private async execCall<T>(params: Record<string, unknown>): Promise<ExecResult<T>> {
    const { apiBaseUrl, apiToken } = this.config.get()
    if (!apiBaseUrl) {
      return { ok: false, error: 'not_configured' }
    }
    if (!(await this.ensureAuthentic(apiBaseUrl))) {
      // Deliberately the same generic reason regardless of cause (unreachable vs. a fake
      // server failing the signature check) -- see isServerAuthentic()'s doc comment for why
      // this app never reveals which check failed.
      return { ok: false, error: 'server_not_authentic' }
    }
    try {
      const resp = await fetch(`${apiBaseUrl.replace(/\/$/, '')}/exec`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token: apiToken, ...params }),
        signal: AbortSignal.timeout(SUBMIT_TIMEOUT_MS)
      })
      return (await resp.json()) as ExecResult<T>
    } catch (err) {
      return { ok: false, error: 'network_error', message: String(err) }
    }
  }

  getOptions(): Promise<ExecResult<AssetSyncOptions>> {
    return this.execCall({ action: 'getOptions' })
  }

  getAsset(serial: string): Promise<ExecResult<{ asset: ExistingAssetRecord | null }>> {
    return this.execCall({ action: 'getAsset', serial })
  }

  submit(data: AssetSubmitData): Promise<ExecResult<Record<string, never>>> {
    return this.execCall({ action: 'submit', data: { ...data, RemoteID: readRustDeskId() } })
  }
}
