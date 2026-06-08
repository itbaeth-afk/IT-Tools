"""Phase 4: Employee bulk import smoke test."""
import io
import urllib.request
import urllib.parse
import http.cookiejar
from openpyxl import Workbook, load_workbook
from app.database import SessionLocal
from app.models import Employee

BASE = 'http://127.0.0.1:8765'
cj = http.cookiejar.CookieJar()
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
op.open(BASE + '/login', data=urllib.parse.urlencode(
    {'username': 'admin', 'password': 'admin'}).encode())
op.open(BASE + '/change-password', data=urllib.parse.urlencode({
    'current_password': 'admin', 'new_password': 'admin1234',
    'confirm_password': 'admin1234'}).encode())


def post_handle_4xx(url, data, headers=None, method='POST'):
    req = urllib.request.Request(url, data=data, method=method,
                                  headers=headers or {})
    try:
        return op.open(req)
    except urllib.error.HTTPError as e:
        return e


def upload_xlsx(buf: io.BytesIO):
    """Build multipart/form-data body manually."""
    boundary = '----X' + '0' * 32
    body = (
        f'--{boundary}\r\n'
        f'Content-Disposition: form-data; name="file"; filename="emps.xlsx"\r\n'
        f'Content-Type: application/vnd.openxmlformats-officedocument.spreadsheetml.sheet\r\n\r\n'
    ).encode() + buf.getvalue() + f'\r\n--{boundary}--\r\n'.encode()
    return body, f'multipart/form-data; boundary={boundary}'


# === 1. Template download has correct headers ===
print('=== 1. Template download ===')
r = op.open(BASE + '/employees/import/template.xlsx')
print(f'  status: {r.status}')
print(f'  content-type:', r.headers.get('content-type', '')[:50])
wb = load_workbook(io.BytesIO(r.read()), read_only=True)
ws = wb.active
header = list(ws.iter_rows(min_row=1, max_row=1, values_only=True))[0]
print(f'  headers: {header}')
print(f'  has name/email/department/branch/phone:',
      header == ('name', 'email', 'department', 'branch', 'phone'))
example = list(ws.iter_rows(min_row=2, max_row=2, values_only=True))[0]
print(f'  example row: {example}')

# === 2. Happy path: import 3 new employees ===
print()
print('=== 2. Happy path: import 3 new ===')
wb = Workbook(); ws = wb.active
ws.append(['name', 'email', 'department', 'branch', 'phone'])
ws.append(['สมชาย ใจดี',  'somchai@bitsoft.app', 'IT', 'Fac.1', '081-001'])
ws.append(['สมหญิง ดีใจ',  'somying@bitsoft.app', 'HR', 'Fac.2', '081-002'])
ws.append(['สมศักดิ์ ขยัน','somsak@bitsoft.app',  'Acc', 'Fac.1', '081-003'])
buf = io.BytesIO(); wb.save(buf); buf.seek(0)
body, ctype = upload_xlsx(buf)
resp = op.open(urllib.request.Request(
    BASE + '/employees/import', data=body, method='POST',
    headers={'Content-Type': ctype}))
final = urllib.parse.unquote(resp.geturl())
print(f'  redirected to: {final[:60]}...')
print(f'  flash mentions "เพิ่ม 3":', 'เพิ่ม 3' in final)
print(f'  flash mentions "อัปเดต 0":', 'อัปเดต 0' in final)

with SessionLocal() as db:
    rows = db.query(Employee).filter(Employee.email.like('som%@bitsoft.app')).all()
    print(f'  DB has {len(rows)} new employees (expect 3)')
    for e in rows:
        print(f'    {e.name} · {e.email} · {e.department}/{e.branch} · {e.phone}')

# === 3. Re-import same file: 3 skipped, 0 created ===
print()
print('=== 3. Re-import same file ===')
buf.seek(0)
body, ctype = upload_xlsx(buf)
resp = op.open(urllib.request.Request(
    BASE + '/employees/import', data=body, method='POST',
    headers={'Content-Type': ctype}))
final = urllib.parse.unquote(resp.geturl())
print(f'  flash mentions "เพิ่ม 0":', 'เพิ่ม 0' in final)
print(f'  flash mentions "ข้าม 3":', 'ข้าม 3' in final)
print(f'  flash mentions "มีอยู่แล้ว":', 'มีอยู่แล้ว' in final)

# === 4. Backfill: update missing dept on existing emp ===
print()
print('=== 4. Backfill missing fields (no overwrite of existing) ===')
# Wipe department from somchai first
with SessionLocal() as db:
    e = db.query(Employee).filter(Employee.email == 'somchai@bitsoft.app').first()
    e.department = None
    db.commit()

wb = Workbook(); ws = wb.active
ws.append(['name', 'email', 'department', 'branch', 'phone'])
ws.append(['สมชาย ใจดี (HR)', 'somchai@bitsoft.app', 'NewDept', 'Fac.1', '081-001'])
buf = io.BytesIO(); wb.save(buf); buf.seek(0)
body, ctype = upload_xlsx(buf)
resp = op.open(urllib.request.Request(
    BASE + '/employees/import', data=body, method='POST',
    headers={'Content-Type': ctype}))
final = urllib.parse.unquote(resp.geturl())
print(f'  flash: {final.split("msg=")[-1].split("&")[0][:100]}')

with SessionLocal() as db:
    e = db.query(Employee).filter(Employee.email == 'somchai@bitsoft.app').first()
    print(f'  emp.name: {e.name!r} (expect updated to "สมชาย ใจดี (HR)")')
    print(f'  emp.department: {e.department!r} (expect "NewDept" — was None, backfilled)')

# === 5. Thai headers also work ===
print()
print('=== 5. Thai header aliases ===')
wb = Workbook(); ws = wb.active
ws.append(['ชื่อ', 'อีเมล', 'แผนก', 'สาขา', 'เบอร์โทร'])
ws.append(['ปกรณ์ ภาษาไทย', 'pakorn@bitsoft.app', 'IT', 'Fac.1', '081-999'])
buf = io.BytesIO(); wb.save(buf); buf.seek(0)
body, ctype = upload_xlsx(buf)
resp = op.open(urllib.request.Request(
    BASE + '/employees/import', data=body, method='POST',
    headers={'Content-Type': ctype}))
final = urllib.parse.unquote(resp.geturl())
print(f'  flash mentions "เพิ่ม 1":', 'เพิ่ม 1' in final)
with SessionLocal() as db:
    e = db.query(Employee).filter(Employee.email == 'pakorn@bitsoft.app').first()
    print(f'  imported: name={e.name!r}, dept={e.department!r}, branch={e.branch!r}, phone={e.phone!r}')

# === 6. Error: missing name column ===
print()
print('=== 6. Error: missing required column "name" ===')
wb = Workbook(); ws = wb.active
ws.append(['email', 'department'])  # No name column at all
ws.append(['noname@bitsoft.app', 'IT'])
buf = io.BytesIO(); wb.save(buf); buf.seek(0)
body, ctype = upload_xlsx(buf)
resp = op.open(urllib.request.Request(
    BASE + '/employees/import', data=body, method='POST',
    headers={'Content-Type': ctype}))
final = urllib.parse.unquote(resp.geturl())
print(f'  flash mentions "ไม่พบคอลัมน์":', 'ไม่พบคอลัมน์' in final)
print(f'  kind=danger:', 'kind=danger' in final)

# === 7. Error: blank name rows skipped with reason ===
print()
print('=== 7. Blank name rows skipped ===')
wb = Workbook(); ws = wb.active
ws.append(['name', 'email'])
ws.append(['', 'blank@bitsoft.app'])  # Empty name
ws.append(['Valid Person', 'valid@bitsoft.app'])
ws.append([None, 'null@bitsoft.app'])  # Null name
buf = io.BytesIO(); wb.save(buf); buf.seek(0)
body, ctype = upload_xlsx(buf)
resp = op.open(urllib.request.Request(
    BASE + '/employees/import', data=body, method='POST',
    headers={'Content-Type': ctype}))
final = urllib.parse.unquote(resp.geturl())
print(f'  flash mentions "เพิ่ม 1":', 'เพิ่ม 1' in final)
print(f'  flash mentions "ข้าม 2":', 'ข้าม 2' in final)
print(f'  blank/null rows skipped with row numbers:',
      'แถว 2: ไม่มีชื่อ' in final or 'แถว 4: ไม่มีชื่อ' in final)

# === 8. Settings UI mentions new buttons ===
print()
print('=== 8. Settings UI has buttons + modal ===')
b = op.open(BASE + '/settings?tab=employees').read().decode('utf-8', 'replace')
checks = {
    'download template button': 'href="/employees/import/template.xlsx"' in b,
    'import modal trigger': 'data-bs-target="#importEmpModal"' in b,
    'modal form action': 'action="/employees/import"' in b,
    'enctype multipart': 'enctype="multipart/form-data"' in b,
    'accept .xlsx': 'accept=".xlsx"' in b,
    'help text on header alias': 'อีเมล, แผนก' in b,
    'help text on backfill behavior': 'เติมข้อมูล' in b,
}
for k, v in checks.items(): print(f'  {k}: {v}')
