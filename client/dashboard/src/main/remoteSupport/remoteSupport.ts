import { existsSync, readFileSync, renameSync, writeFileSync } from 'fs'
import { dirname, join } from 'path'

// Remote Support (RustDesk) -- see platform/backend/app/remote_support.py and
// client/process-control-service/RemoteSupportWorker.cs. This user-mode app can't change
// RustDesk's settings itself (RustDesk requires an elevated caller), so it only relays: the
// server's signed `remote_config` frame goes into the service's inbox untouched (the service
// verifies the signature), and the RustDesk ID the service reads back goes up to the server.

const DATA_DIR = join(process.env.ProgramData || 'C:\\ProgramData', 'ITAssetSync', 'RemoteSupport')
const REQUEST_PATH = join(DATA_DIR, 'inbox', 'config-request.json')
const STATUS_PATH = join(DATA_DIR, 'status.json')

export const RUSTDESK_INSTALL_DIR = join(process.env.ProgramFiles || 'C:\\Program Files', 'RustDesk')

/** <install dir>\RustDesk -- where the installer leaves RustDesk's setup file and where the
 * update button downloads a new one. Sibling of the Dashboard folder, under Program Files. */
export function rustDeskSetupDir(dashboardExePath: string): string {
  return join(dirname(dirname(dashboardExePath)), 'RustDesk')
}

export interface RemoteConfigFrame {
  type: 'remote_config'
  config: string
  signature: string
}

export function isRemoteConfigFrame(msg: unknown): msg is RemoteConfigFrame {
  const m = msg as Partial<RemoteConfigFrame> | null
  return (
    !!m && m.type === 'remote_config' && typeof m.config === 'string' && typeof m.signature === 'string'
  )
}

/** Hands the frame to the service. Silently skipped when the service hasn't created its inbox
 * yet (older service build, or not installed) -- the server sends the frame again on every
 * reconnect. */
export function forwardRemoteConfig(frame: RemoteConfigFrame): void {
  const inbox = dirname(REQUEST_PATH)
  if (!existsSync(inbox)) return
  try {
    const tmp = `${REQUEST_PATH}.tmp`
    writeFileSync(tmp, JSON.stringify({ config: frame.config, signature: frame.signature }), 'utf-8')
    renameSync(tmp, REQUEST_PATH)
  } catch {
    // Best-effort, same as above.
  }
}

/** RustDesk ID as last read by the service, or '' if unknown. */
export function readRustDeskId(): string {
  try {
    const status = JSON.parse(readFileSync(STATUS_PATH, 'utf-8')) as { rustDeskId?: unknown }
    return typeof status.rustDeskId === 'string' ? status.rustDeskId : ''
  } catch {
    return ''
  }
}
