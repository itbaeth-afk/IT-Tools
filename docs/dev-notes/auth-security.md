# Auth, sessions & security

> Split out of `CLAUDE.md` on 2026-10-23, content unchanged. A quoted
> section name like "see X" refers to a `## X` heading in one of the
> files in this folder; find it with `grep -rn "## X" docs/dev-notes`.

## Authentication model

Two paths, both supported:

1. **Phase A (legacy):** `?token=<API_TOKEN>` in the query string. Static
   shared secret in `.env`. The collector falls back to this when no
   Bearer cache exists. Plan to retire once every `.exe` in the field
   has been rebuilt with login support.
2. **Phase B (current):** `Authorization: Bearer <jwt>`. User logs in
   via `/api/auth/login` (username + password → token + expiry, 90-day
   `TOKEN_LIFETIME` in `auth_api.py`). Token cached in a folder next to
   the running exe/script (`Get-SessionPath` in `ITAssetSync.ps1` —
   `ITAssetSync-data\session.json`), **not** `%LOCALAPPDATA%`, so a
   logged-in session follows the USB stick the collector ships on from
   machine to machine instead of asking to log in again on every new PC.
   Falls back to `%LOCALAPPDATA%\ITAssetSync\session.json` only if the
   exe's own folder isn't writable (e.g. a write-protected USB). Accepted
   tradeoff, confirmed with the client: a lost/borrowed USB carries a live
   session for up to 90 days until someone explicitly logs out or the
   token is revoked — this was a deliberate choice, not an oversight.

**User-facing summary (re-confirmed on request, not a new feature):** log
in once, on any machine, and both the login *and* the server URL are
already effectively "remembered" the moment the same `.exe` is plugged
into a different machine — no second login needed until 90 days pass or
someone explicitly logs out. Two independent things make this true
together:
- The **session** (`session.json`) lives next to the exe itself (see
  above), so it travels with the USB stick, not with any one PC.
- The **server URL** is normally never machine-specific at all — it's
  baked into `config.json` at build time (see "Build collector .exe"),
  so every machine already has the right URL from the moment the `.exe`
  is copied there, with nothing to "remember" per machine in the first
  place. (The one exception: if someone manually uses "เปลี่ยน URL ของ
  เซิร์ฟเวอร์" to point at a different backend, that override is saved to
  *that specific machine's* `%LOCALAPPDATA%\ITAssetSync\server.json` and
  does **not** follow the USB stick — by design, since overriding the URL
  is a per-machine escape hatch, not something that should silently
  propagate everywhere else the same exe gets plugged in.)
Re-verified for real this session: launching the real compiled `.exe`
with a still-valid cached `session.json` skipped the Login dialog
entirely and went straight to `Show-MainWindow` with real data from the
real production backend (see "Real end-to-end launch test" under "UI
redesign" → Status checkpoint).

The `/exec` endpoint checks Bearer first, then falls back to `?token=`.

## Web session cookie security (`https_only`, `APP_URL`)

`SessionMiddleware` in `main.py` sets `https_only=settings.app_url.startswith("https://")`
and `same_site="strict"` — **`https_only` is derived from `APP_URL`, not a
separate flag.** `APP_URL` was already the documented dev/prod signal
(`http://127.0.0.1:8765` default for local/LAN use with no TLS in front,
`https://your-real-host` once real TLS terminates in front of the app —
Cloudflare, a reverse proxy, an ALB, whatever), so reusing it here means
there's nothing new to keep in sync, and the default is safe: leave
`APP_URL` as `http://...` and nothing changes from before this existed.

- This only reads the **env-configured** `Settings.app_url` (checked once
  at process startup), not the **DB-backed** `runtime_config.app_url()` an
  admin can edit live from Settings → ระบบ. Middleware is wired up once at
  import time, before there's a request (or a natural moment to open a DB
  session) to read a runtime setting from — flipping `https_only` needs a
  container restart regardless of which source it reads, so there's no
  real benefit to a live-editable source here, only the cost of adding a
  startup-time DB dependency to what's really just deployment config.
- `APP_URL` must be listed under `docker-compose.yml`'s `app:` service
  `environment:` block to actually reach the container — compose does
  **not** auto-forward every host `.env` var, same gotcha already hit once
  with `SERVER_SIGNING_PRIVATE_KEY_B64` (see "Server-authenticity
  signing"). It's already there; don't remove it.
- **Rollout order matters, same shape as the signing-key rollout**: only
  set `APP_URL=https://...` in the real `.env` *after* confirming HTTPS
  actually works end-to-end (browser loads the real domain over `https://`
  with a valid cert, no warnings) — flipping it before that makes the
  browser refuse to store the now-`Secure` session cookie at all over a
  plain `http://` connection, which silently breaks login for every user
  until `APP_URL` is reverted.

## Web admin password change (`/change-password`)

Two distinct paths through the same route, both gated on
`request.session["must_change_password"]` (set at login from
`User.must_change_password`):

- **Forced first-login change** (new account, or an admin reset one):
  `change_password.html` hides the "รหัสผ่านปัจจุบัน" field entirely, and
  `change_password_submit()` skips requiring/verifying it —
  `current_password` is `Form("")` (optional), not `Form(...)`. The user
  already proved they know *some* valid password by logging in with it;
  re-asking for it here is friction with no real security benefit, since
  this step only exists to replace a temporary/admin-set password with
  one the user actually knows.
- **Voluntary change** (`must_change_password` not set): current password
  is still required and verified exactly as before — this is the only
  path where it's genuinely acting as re-authentication.
- **"New password must not equal the old one" is checked via
  `verify_password(new_password, user.password_hash)`**, not by comparing
  the new password string against a typed `current_password` string —
  the latter doesn't work when `current_password` is blank (the forced
  path), and comparing against the actual hash is correct in both paths
  anyway.
- Both the new-password and confirm-password fields get a "แสดง/ซ่อน"
  (show/hide) toggle button (`data-toggle-password="<input id>"`, generic
  inline JS at the bottom of `change_password.html`) — present in both
  the forced and voluntary views. `current_password` doesn't get one.

## Login lockout: per-account, not per-IP/per-machine (2026-09-02)

**Confirmed decision, discussed explicitly with the user**: `authenticate()`'s
lockout in `auth.py` locks a `username` account-wide (any IP/machine),
not per-source. The user asked whether it should instead lock only the
specific machine an attacker is guessing from, so a legitimate admin on a
different machine could keep working — **this was evaluated and rejected**:
a per-IP/per-machine-only lockout is trivially defeated by an attacker with
access to more than one IP (VPN, proxy, botnet — exactly the "what if
machines 2, 3, 4, 5, 6... also try" follow-up the user raised themselves) —
each new source gets a fresh allowance of `settings.lockout_attempts` (5)
tries before it locks, so a distributed attacker could brute-force
indefinitely. Account-wide lockout is the correct backstop against that;
weakening it to fix the "attacker can lock out the real admin" annoyance
would trade a real, working defense for one that no longer defends
anything against a moderately-resourced attacker.

**What was built instead** (mitigates the actual annoyance without
weakening the lockout):
- The lock is **already temporary** (`locked_until = now + lockout_minutes`,
  default 15 min — not permanent; only `is_locked` is admin-set-permanent)
  and any other still-logged-in supervisor/admin can clear it early via
  the pre-existing `/users/{id}/unlock` — neither of these needed building,
  just re-confirming they already cover this.
- **New: the affected account is notified directly the instant the lock
  trips** — `auth.py`'s `_notify_account_locked()`, called from both
  `authenticate()`'s wrong-password lockout branch and
  `authenticate_totp()`'s wrong-TOTP-code lockout branch. Reaches them via
  **Telegram** (if `telegram_chat_id` is linked) precisely because that's
  the one channel that still works while they're locked out of the web
  dashboard and can't see the bell — a plain `Notification` bell row
  (`WebNotificationKind.SYSTEM`, a kind reserved for exactly this since
  before this feature existed but never used until now) is added too, so
  there's a record once they're back in. **Deliberately bypasses
  `user.notify_telegram`** (unlike `assignment.web_notify()`'s generic
  mirror) — that toggle is a preference for routine notifications, not
  something a possible-brute-force alert should be silenceable by.
  Message recommends changing the password once back in, and — if TOTP
  isn't already on — enabling it, since that's the strongest actual
  mitigation available (see below).
- **New: self-service TOTP recovery codes**, since 2FA already existed
  (scan QR → enter 6-digit code → done, unchanged) but had no backup path
  if the phone/app was ever lost — an admin's only recourse before this
  was asking another admin to disable 2FA for them via
  `/users/{id}/disable-totp`.

## TOTP recovery codes

`TotpRecoveryCode` (new table) — one single-use backup code per row, a
set of 10 issued the moment `totp_setup_submit()` successfully turns TOTP
on, or via the new self-service `POST /totp-setup/recovery-codes/regenerate`
(password re-auth required, same reasoning as `/totp-disable` — a
hijacked session shouldn't be able to quietly mint a fresh set for itself
to read). **Numeric-only, not hex/alphanumeric** — deliberately, so the
existing 6-digit-code input on `/totp-challenge` (`inputmode="numeric"`)
keeps working for these too with only a wider `maxlength`/`pattern`
(6→14), no separate field or input-mode switch needed. Displayed grouped
as `12345-67890` for readability (`format_recovery_code()`); the hyphen
is stripped again before hashing/comparing.

- **Same "never store the raw value, only its hash" precedent as
  `PasswordResetToken`** (`auth.py`'s `_hash_token()`, reused directly).
  Shown to the user **exactly once** — `totp_setup_submit()` and the
  regenerate route both render `totp_setup.html` directly (not a
  redirect — a redirect can't carry the raw codes safely, and the DB
  already only holds their hash by the time the response is built) with
  a "คัดลอกทั้งหมด" (clipboard) button and a "ดาวน์โหลดเป็นไฟล์ .txt" button.
  The download button builds a plain `Blob`/`URL.createObjectURL()`, not
  a base64 `data:` URI — see the Endpoint Smart Guard `.itkey` bug
  write-up elsewhere in this file for why a base64 `data:` URI is the
  wrong tool whenever the goal is a file whose saved bytes must literally
  match a string.
- **Regenerating deletes every prior row for that user first** — old
  codes stop working the instant new ones are issued, same
  "regenerating invalidates everything old" precedent as the Endpoint
  Smart Guard Api Key.
- **`auth.authenticate_recovery_code(db, user, code, ip, user_agent)`**
  is tried first in `totp_challenge_submit()`, before the normal
  `authenticate_totp()` call — returns `None` (not an `AuthResult`) on a
  non-match, so the caller falls through to `authenticate_totp()` for the
  usual wrong-code/lockout handling. This means **a wrong or reused
  recovery-code guess is NOT a separate, unlimited attack surface** — it
  just falls through and gets counted by the exact same
  `failed_attempts`/lockout logic a wrong 6-digit code already uses, with
  no extra rate-limiting code needed.
- On a successful redemption, `AuthResult.recovery_codes_remaining` is
  set (a new field on the dataclass, `None` on every other path) so
  `totp_challenge_submit()` can flash "เข้าสู่ระบบด้วยรหัสสำรอง เหลืออีก N
  ชุด" — nudging the admin to regenerate once running low, rather than
  silently letting them run out with no warning.

**DB migration** (run once on each environment; a fresh install's
`create_all()` makes this table automatically):
```bash
docker compose exec db psql -U itasset -d itasset -c "
CREATE TABLE IF NOT EXISTS totp_recovery_codes (
  id SERIAL PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id),
  code_hash VARCHAR(64) NOT NULL UNIQUE,
  used_at TIMESTAMP,
  created_at TIMESTAMP DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_totp_recovery_codes_user_id ON totp_recovery_codes (user_id);
CREATE INDEX IF NOT EXISTS ix_totp_recovery_codes_code_hash ON totp_recovery_codes (code_hash);
"
```

**Tested**: full `TestClient` run against a temp SQLite DB — enable 2FA →
10 recovery codes shown once; log in via a recovery code (bypassing the
live 6-digit code entirely) grants a session and flashes the correct
remaining-count warning; that same code is rejected on reuse; a normal
6-digit TOTP login still works unaffected; regenerating invalidates every
previously-shown code immediately; 5 wrong passwords lock the account,
fire a bell notification (`WebNotificationKind.SYSTEM`) and a Telegram
outbox row (only when `telegram_chat_id` is set — confirmed a user with
none gets just the bell, no crash, no phantom outbox row) and correctly
keep rejecting the *correct* password while still locked; 5 wrong TOTP
codes trigger the same lockout+notification path; a supervisor's existing
`/users/{id}/unlock` still clears the lock early exactly as before.

## Server-authenticity signing (anti-piracy)

Lets the collector `.exe` refuse to talk to any backend that isn't yours —
e.g. a look-alike server someone stands up to dodge paying for a real
deployment. A shared static secret (like `API_TOKEN`) can't do this: it's
just a string embedded in the `.exe`, and a fake server the attacker
controls has no obligation to check it. This uses a real RSA
challenge/response instead — `POST /api/auth/verify-server` signs a
client-chosen nonce with a private key that only the real server holds;
the collector verifies the signature against a public key baked into
`client/config.json` at build time. A fake server can't produce a
signature the embedded public key will accept, no matter how much of the
`.exe` was reverse-engineered, because the private key never leaves the
real server and can't be derived from valid signatures or from the `.exe`
itself.

- **Algorithm**: RSA-2048, PKCS1v15 padding, SHA256 — chosen because both
  Python's `cryptography` (server) and .NET's `RSA.VerifyData` (client)
  implement it identically with zero configuration knobs to get wrong,
  unlike PSS (which has salt-length parameters that must match exactly).
- **Client verifies via raw `RSAParameters` (Modulus + Exponent), not
  PEM.** `RSA.ImportFromPem()` is .NET 5+/Core-only — PowerShell 5.1
  (Windows PowerShell, what ps2exe compiles for) runs on .NET Framework,
  which never got that method. `RSA.Create()` +
  `.ImportParameters(RSAParameters)` is the classic API and works on both,
  so `client/config.json` stores `serverPublicKeyModulus` /
  `serverPublicKeyExponent` as raw base64 byte arrays instead of a PEM
  blob. See `Test-ServerSignature` in `ITAssetSync.ps1`.
- **Private key stored as base64, not raw PEM, in `.env`.** A PEM block's
  literal newlines don't survive being pasted as a single `.env` /
  docker-compose environment value reliably — `SERVER_SIGNING_PRIVATE_KEY_B64`
  is the base64 of the whole PEM file, decoded once in
  `auth_api.verify_server()`. `docker-compose.yml`'s `app` service must
  pass this through explicitly (`SERVER_SIGNING_PRIVATE_KEY_B64:
  ${SERVER_SIGNING_PRIVATE_KEY_B64:-}`) — compose does NOT auto-forward
  every host `.env` var into the container, only ones explicitly listed
  under `environment:`.
- **Never reveal *why* a connection was refused.** `Test-ServerAuthentic`
  in `ITAssetSync.ps1` reports a signature failure with the exact same
  generic reason (`ไม่สามารถเชื่อมต่อได้ กรุณาตรวจสอบ URL`) as a plain
  network failure — someone probing a fake server against a real `.exe`
  gets no signal telling them which check actually failed. Don't add a
  distinct "signature invalid" message anywhere in this path.
- **Skipped entirely for `127.0.0.1`/`localhost` URLs.**
  `Test-ServerAuthentic` checks the URL before calling
  `Test-ServerSignature` — same dev-build exception `build.ps1` already
  uses for the placeholder-token check. Without this, ordinary local
  backend development (a bare `uvicorn` run with no signing key
  configured) would refuse to let the collector past the connection check
  at all, since a local dev server has no `SERVER_SIGNING_PRIVATE_KEY_B64`
  by default.
- **Deliberately unauthenticated endpoint.** Signing an attacker-chosen
  nonce with a private key leaks nothing about that key — that's the
  security property RSA signatures are built on — so `/api/auth/verify-server`
  needs no auth gate before the handshake.
- **500s if the key isn't configured.** This is intentional (not a bug to
  wrap in try/except) — it's a deployment misconfiguration, not a
  request-time failure, and should be loud in the server logs rather than
  silently returning a fake signature.

**Generating a key pair** (run inside the app container so the
`cryptography` version matches `requirements.txt` exactly):
```bash
docker compose exec app python -c "
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization
import base64
key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
print('SERVER_SIGNING_PRIVATE_KEY_B64=' + base64.b64encode(pem).decode())
n = key.public_key().public_numbers()
n_bytes = n.n.to_bytes((n.n.bit_length()+7)//8, 'big')
e_bytes = n.e.to_bytes((n.e.bit_length()+7)//8, 'big')
print('serverPublicKeyModulus:', base64.b64encode(n_bytes).decode())
print('serverPublicKeyExponent:', base64.b64encode(e_bytes).decode())
"
```
Copy the `SERVER_SIGNING_PRIVATE_KEY_B64=...` line straight into `.env` —
**never paste the private key value into a chat/AI session**; only the
`serverPublicKeyModulus`/`serverPublicKeyExponent` lines are safe to share
(they're public by design).

**Rollout order matters** — a collector build with the public key baked in
will refuse to connect to ANY server until that exact key pair is live on
the real backend. Getting this backwards breaks every deployed `.exe`
simultaneously:
1. Generate the key pair (above).
2. Add `SERVER_SIGNING_PRIVATE_KEY_B64` to the real `.env` on TrueNAS.
3. `docker compose up -d --build app` and confirm `/api/auth/verify-server`
   responds (any reachable client, or `curl`, with a nonce).
4. Only now add `serverPublicKeyModulus`/`serverPublicKeyExponent` to
   `client/config.json` and rebuild the `.exe`.
5. Redistribute the new `.exe`. Old already-deployed `.exe` builds are
   unaffected either way — they don't have this check compiled in at all.
