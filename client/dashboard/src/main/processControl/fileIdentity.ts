import { execFile } from 'child_process'
import { createHash } from 'crypto'
import { createReadStream } from 'fs'
import { readdir } from 'fs/promises'
import { join } from 'path'

const DISCOVERY_MAX_DEPTH = 4
const DISCOVERY_MAX_COUNT = 300

export interface FileIdentityInfo {
  signatureStatus: 'valid' | 'not-signed' | 'invalid' | 'unknown'
  signerName: string | null
  fileVersion: string | null
  productName: string | null
}

/** Streaming SHA256 - no new dependency, Node's crypto module already does this. Used only when
 * a component's on-disk (size, mtime) don't match what was last recorded (see
 * processControlService.ts's refreshApprovedApplications()) - never on every rescan of an
 * unchanged file, per the performance requirement. */
export function hashFile(path: string): Promise<string> {
  return new Promise((resolve, reject) => {
    const hash = createHash('sha256')
    const stream = createReadStream(path)
    stream.on('error', reject)
    stream.on('data', (chunk: string | Buffer) => hash.update(chunk))
    stream.on('end', () => resolve(hash.digest('hex')))
  })
}

/** Recursively finds .exe files under installLocation, capped so one unusually large install
 * folder can't make a rescan hang or balloon memory - callers surface `truncated` rather than
 * silently dropping the excess (see ApprovedApplication.componentsTruncated). Skips directories
 * it can't read (permissions, junctions it can't follow) rather than failing the whole scan. */
export async function discoverExecutables(
  installLocation: string
): Promise<{ paths: string[]; truncated: boolean }> {
  const found: string[] = []
  let truncated = false

  async function walk(dir: string, depth: number): Promise<void> {
    if (truncated || found.length >= DISCOVERY_MAX_COUNT) {
      truncated = true
      return
    }
    if (depth > DISCOVERY_MAX_DEPTH) {
      truncated = true
      return
    }
    let entries
    try {
      entries = await readdir(dir, { withFileTypes: true })
    } catch {
      return
    }
    for (const entry of entries) {
      if (found.length >= DISCOVERY_MAX_COUNT) {
        truncated = true
        return
      }
      const fullPath = join(dir, entry.name)
      if (entry.isDirectory()) {
        await walk(fullPath, depth + 1)
      } else if (entry.isFile() && entry.name.toLowerCase().endsWith('.exe')) {
        found.push(fullPath)
      }
    }
  }

  await walk(installLocation, 0)
  return { paths: found, truncated }
}

// Same [Console]::OutputEncoding/$OutputEncoding UTF-8 lines every inline PowerShell script in
// this codebase needs (see systemInfoService.ts) - Windows PowerShell 5.1's console defaults to
// the system codepage, which corrupts non-ASCII signer names (e.g. a company name with accented
// characters) once Node decodes stdout as UTF-8.
function buildScript(pathsJson: string): string {
  return `
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$paths = ConvertFrom-Json '${pathsJson}'
$results = @($paths | ForEach-Object {
  $p = $_
  $result = [PSCustomObject]@{
    path = $p
    signatureStatus = 'unknown'
    signerName = $null
    fileVersion = $null
    productName = $null
  }
  try {
    $sig = Get-AuthenticodeSignature -FilePath $p -ErrorAction Stop
    $result.signatureStatus = switch ($sig.Status) {
      'Valid' { 'valid' }
      'NotSigned' { 'not-signed' }
      default { 'invalid' }
    }
    if ($sig.SignerCertificate) {
      $result.signerName = $sig.SignerCertificate.Subject
    }
  } catch {}
  try {
    $vi = (Get-Item -LiteralPath $p -ErrorAction Stop).VersionInfo
    $result.fileVersion = $vi.FileVersion
    $result.productName = $vi.ProductName
  } catch {}
  $result
})
ConvertTo-Json -InputObject $results -Compress
`
}

/** One PowerShell invocation for the whole batch of paths, not one process spawn per file - see
 * the performance requirement in the plan. Returns 'unknown'/nulls for any path that couldn't be
 * read rather than failing the whole batch. */
export function getFileIdentities(paths: string[]): Promise<Map<string, FileIdentityInfo>> {
  return new Promise((resolve) => {
    if (paths.length === 0) {
      resolve(new Map())
      return
    }
    const pathsJson = JSON.stringify(paths).replace(/'/g, "''")
    const env = { ...process.env }
    delete env.ELECTRON_RUN_AS_NODE
    execFile(
      'powershell.exe',
      ['-NoProfile', '-NonInteractive', '-Command', buildScript(pathsJson)],
      { env, timeout: 60000, maxBuffer: 16 * 1024 * 1024 },
      (error, stdout) => {
        const result = new Map<string, FileIdentityInfo>()
        if (error) {
          resolve(result)
          return
        }
        try {
          const parsed = JSON.parse(stdout.trim()) as Array<{
            path: string
            signatureStatus: FileIdentityInfo['signatureStatus']
            signerName: string | null
            fileVersion: string | null
            productName: string | null
          }>
          for (const entry of parsed) {
            result.set(entry.path, {
              signatureStatus: entry.signatureStatus,
              signerName: entry.signerName,
              fileVersion: entry.fileVersion,
              productName: entry.productName
            })
          }
        } catch {
          // leave result empty - callers treat missing entries as 'unknown'/nulls
        }
        resolve(result)
      }
    )
  })
}
