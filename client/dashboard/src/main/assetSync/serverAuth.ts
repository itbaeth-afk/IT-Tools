import { constants, createPublicKey, randomBytes, verify, type KeyObject } from 'crypto'

// RSA-2048 public key that verifies the real IT Asset Sync backend's identity -- see CLAUDE.md
// "Server-authenticity signing (anti-piracy)". Ported from ITAssetSync.ps1's Test-ServerSignature
// (same algorithm: PKCS1v15 padding, SHA256, a 32-byte client-chosen nonce) so this app refuses to
// talk to a look-alike server the same way the PowerShell collector already does. These two
// values are the PUBLIC half of the key pair -- safe to commit, not a secret (the private key
// that actually signs never leaves the real server). Copied verbatim from client/config.json,
// which bakes the same values into the PowerShell collector's .exe at build time.
const SERVER_PUBLIC_KEY_MODULUS_B64 =
  'xuOpLE2FBFtRY+Gtfpe7PPAJxM9oTNY9yYDV4ILA+U2oYEQpcK0jl0eDmnQ0HJIfy9Ruw880q2JL538kVyFNpfP/QtqjXBV/iBPPVqfPJ7rZxA5b1gC9AmDafXIsk1injN0FWPfiBf8hEkxt/XbyGApZROvNgmFywxr1nyiDljTkQDp1BK6eqp4tqL62YXnr+2RUvQdu6NhgjWH1YZ0v1TEvkKrw08ciB2ny2mZftEa3llBR3RSmDBh9GxyEGn3hbP3gTqmpgL49eLICoJ6rPVVwZ2GrEb0H0DEZlM9RfDtl/vZTX42lcERJhXT1U6Ue2TKI6llbdWzA7EzVpHKV0Q=='
const SERVER_PUBLIC_KEY_EXPONENT_B64 = 'AQAB'

const VERIFY_TIMEOUT_MS = 8_000

function base64ToBase64Url(b64: string): string {
  return b64.replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
}

let cachedPublicKey: KeyObject | null = null
function getPublicKey(): KeyObject {
  if (!cachedPublicKey) {
    cachedPublicKey = createPublicKey({
      key: {
        kty: 'RSA',
        n: base64ToBase64Url(SERVER_PUBLIC_KEY_MODULUS_B64),
        e: base64ToBase64Url(SERVER_PUBLIC_KEY_EXPONENT_B64)
      },
      format: 'jwk'
    })
  }
  return cachedPublicKey
}

/** Proves the server at `apiBaseUrl` holds the real private key before this app trusts it with
 * asset data -- see ITAssetSync.ps1's Test-ServerAuthentic for the identical algorithm and the
 * reasoning behind every choice below (never distinguishing a signature failure from a plain
 * network failure, skipping the check for localhost, etc.). A plain shared API token can't serve
 * this purpose on its own -- it's just a string a look-alike server has no obligation to check;
 * this instead asks the server to sign a nonce this app just made up, which only the real
 * private key (never shipped anywhere) can produce a valid signature for. */
export async function isServerAuthentic(apiBaseUrl: string): Promise<boolean> {
  // Same dev-build exception the PowerShell collector's build.ps1/Test-ServerAuthentic use --
  // a bare local `uvicorn` run during development has no signing key configured at all.
  if (/127\.0\.0\.1|localhost/i.test(apiBaseUrl)) return true
  try {
    const nonce = randomBytes(32)
    const resp = await fetch(`${apiBaseUrl.replace(/\/$/, '')}/api/auth/verify-server`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ nonce: nonce.toString('base64') }),
      signal: AbortSignal.timeout(VERIFY_TIMEOUT_MS)
    })
    if (!resp.ok) return false
    const data = (await resp.json()) as { signature?: string }
    if (!data.signature) return false
    return verify(
      'RSA-SHA256',
      nonce,
      { key: getPublicKey(), padding: constants.RSA_PKCS1_PADDING },
      Buffer.from(data.signature, 'base64')
    )
  } catch {
    return false
  }
}
