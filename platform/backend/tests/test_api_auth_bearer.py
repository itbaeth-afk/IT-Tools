"""Phase 6: .exe Bearer auth — backend smoke test."""
import json
import urllib.request
import urllib.parse
import urllib.error
from datetime import datetime, timedelta
from app.database import SessionLocal
from app.models import User, UserRole, ApiToken, Asset, AssetStatus
from app.auth import hash_password
from app.config import get_settings
import app.main

BASE = 'http://127.0.0.1:8765'
LEGACY_TOKEN = get_settings().api_token


def post_json(url, payload, headers=None):
    body = json.dumps(payload).encode('utf-8')
    h = {'Content-Type': 'application/json', **(headers or {})}
    req = urllib.request.Request(url, data=body, method='POST', headers=h)
    try:
        return urllib.request.urlopen(req).read().decode('utf-8'), 200
    except urllib.error.HTTPError as e:
        return e.read().decode('utf-8'), e.code


# Make sure we have a known admin user with known password
with SessionLocal() as db:
    u = db.query(User).filter(User.username == 'admin').first()
    if u:
        u.password_hash = hash_password('admin1234')
        u.is_active = True
        u.is_locked = False
        u.failed_attempts = 0
        u.locked_until = None
        u.must_change_password = False
        db.commit()
        admin_id = u.id
    else:
        u = User(username='admin', password_hash=hash_password('admin1234'),
                 full_name='IT Admin', role=UserRole.SUPERVISOR, is_active=True)
        db.add(u); db.commit(); admin_id = u.id

print('=== 1. POST /api/auth/login with bad creds → 401 ===')
body, code = post_json(BASE+'/api/auth/login',
                       {'username':'admin','password':'wrong'})
print(f'  status: {code} (expect 401)')
print(f'  body: {body[:80]}')

print()
print('=== 2. POST /api/auth/login with good creds → 200 + token ===')
body, code = post_json(BASE+'/api/auth/login',
                       {'username':'admin','password':'admin1234',
                        'label':'TEST-MACHINE-001'})
print(f'  status: {code} (expect 200)')
j = json.loads(body)
TOKEN = j.get('token')
print(f'  token: {TOKEN[:20]}... (length {len(TOKEN)})')
print(f'  expires_at: {j.get("expires_at")}')
print(f'  user.username: {j.get("user",{}).get("username")}')
print(f'  user.role: {j.get("user",{}).get("role")}')

# Verify ApiToken row exists + hash stored not raw
with SessionLocal() as db:
    rows = db.query(ApiToken).all()
    print(f'  ApiToken rows: {len(rows)} (expect 1)')
    r = rows[0]
    print(f'  hash != raw (raw stored?): {r.token_hash != TOKEN}')
    print(f'  hash length: {len(r.token_hash)} (expect 64 = sha256 hex)')
    print(f'  label: {r.label!r} (expect TEST-MACHINE-001)')
    print(f'  user_id: {r.user_id} (expect {admin_id})')

print()
print('=== 3. GET /api/auth/me with Bearer → 200 + user info ===')
req = urllib.request.Request(BASE+'/api/auth/me',
        headers={'Authorization':'Bearer '+TOKEN})
body = urllib.request.urlopen(req).read().decode('utf-8')
print(f'  body: {body}')

print()
print('=== 4. GET /api/auth/me without Bearer → 401 ===')
req = urllib.request.Request(BASE+'/api/auth/me')
try: urllib.request.urlopen(req)
except urllib.error.HTTPError as e: print(f'  status: {e.code} (expect 401)')

print()
print('=== 5. /exec with Bearer → works (Phase B path) ===')
payload = {'data':{'SerialNumber':'SN-BEARER-001','PCName':'PC-BEARER',
                   'CPU':'i7','StockOnly':True}}
body, code = post_json(BASE+'/exec?action=submit', {**payload,'action':'submit'},
                        headers={'Authorization':'Bearer '+TOKEN})
print(f'  status: {code}, body: {body}')

# Verify Asset created + audit actor = admin (not "legacy" or "collector")
with SessionLocal() as db:
    a = db.query(Asset).filter(Asset.serial_number=='SN-BEARER-001').first()
    print(f'  Asset created: {a is not None}')
    if a:
        events = list(a.history)
        if events:
            print(f'  AssetHistory.actor: {events[-1].actor!r} (expect "admin")')

print()
print('=== 6. /exec with legacy ?token= still works ===')
body, code = post_json(
    BASE+f'/exec?token={LEGACY_TOKEN}&action=submit',
    {'token':LEGACY_TOKEN,'action':'submit',
     'data':{'SerialNumber':'SN-LEGACY-001','PCName':'PC-LEGACY','StockOnly':True}})
print(f'  status: {code}, ok={json.loads(body).get("ok")}')

with SessionLocal() as db:
    a = db.query(Asset).filter(Asset.serial_number=='SN-LEGACY-001').first()
    if a:
        events = list(a.history)
        if events:
            print(f'  AssetHistory.actor: {events[-1].actor!r} (expect "legacy")')

print()
print('=== 7. /exec with no auth at all → Unauthorized ===')
body, code = post_json(BASE+'/exec', {'action':'ping'})
j = json.loads(body)
print(f'  ok={j.get("ok")}, error={j.get("error")!r} (expect Unauthorized)')

print()
print('=== 8. POST /api/auth/logout revokes token ===')
req = urllib.request.Request(BASE+'/api/auth/logout', method='POST',
        headers={'Authorization':'Bearer '+TOKEN})
body = urllib.request.urlopen(req).read().decode('utf-8')
print(f'  logout body: {body}')

with SessionLocal() as db:
    r = db.query(ApiToken).filter(ApiToken.token_hash != '').first()
    print(f'  ApiToken.revoked_at set: {r.revoked_at is not None}')

# Verify revoked token no longer works
req = urllib.request.Request(BASE+'/api/auth/me',
        headers={'Authorization':'Bearer '+TOKEN})
try: urllib.request.urlopen(req)
except urllib.error.HTTPError as e:
    print(f'  /me after logout: {e.code} (expect 401)')

print()
print('=== 9. Disabled user → Bearer stops working immediately ===')
# Login again to get fresh token
body, code = post_json(BASE+'/api/auth/login',
                       {'username':'admin','password':'admin1234'})
TOKEN2 = json.loads(body)['token']

# Disable the user
with SessionLocal() as db:
    u = db.get(User, admin_id)
    u.is_active = False
    db.commit()

req = urllib.request.Request(BASE+'/api/auth/me',
        headers={'Authorization':'Bearer '+TOKEN2})
try: urllib.request.urlopen(req)
except urllib.error.HTTPError as e:
    print(f'  /me with disabled user: {e.code} (expect 401)')

# Re-enable for follow-up tests
with SessionLocal() as db:
    u = db.get(User, admin_id); u.is_active = True; db.commit()

print()
print('=== 10. Locked-out user gets generic 401 from API too ===')
# Trigger 5 failed attempts to lock
for _ in range(5):
    post_json(BASE+'/api/auth/login', {'username':'admin','password':'wrong'})
body, code = post_json(BASE+'/api/auth/login',
                       {'username':'admin','password':'admin1234'})
print(f'  After 5 failures, correct pw → {code} (expect 401 — temp locked)')

# Clear lockout
with SessionLocal() as db:
    u = db.get(User, admin_id)
    u.locked_until = None; u.failed_attempts = 0
    db.commit()
