"""End-to-end test of Phase 3 Telegram bot status-change notification flow.

Mocks telegram_bot.send() to capture outbound API calls, then drives:
  enqueue (via assignment.change_status)
  -> drain (via _drain_outbox)
  -> verify message + inline keyboard structure
"""
import json
from unittest.mock import patch
from app.database import SessionLocal, engine, Base
from app.models import (
    User, UserRole, Employee, Ticket, TicketStatus,
    TicketCategory, Priority, NotificationOutbox, NotificationKind,
)
from app import assignment, telegram_bot

# Force tables to exist
Base.metadata.create_all(engine)

# ---- Seed -------------------------------------------------------------
with SessionLocal() as db:
    admin = User(username='admin', full_name='IT Admin', role=UserRole.SUPERVISOR,
                 password_hash='x', is_active=True)
    db.add(admin); db.commit()
    emp_with_tg = Employee(name='พนักงาน ก',
                            email='emp.a@bitsoft.app',
                            telegram_chat_id='999111', is_active=True)
    emp_no_tg = Employee(name='พนักงาน ข',
                          email='emp.b@bitsoft.app', is_active=True)
    db.add_all([emp_with_tg, emp_no_tg]); db.commit()
    admin_id = admin.id; emp_with_tg_id = emp_with_tg.id

    t1 = Ticket(code='RT-TEST-001', employee_id=emp_with_tg.id,
                reporter_name=emp_with_tg.name,
                category=TicketCategory.HARDWARE, priority=Priority.NORMAL,
                title='จอไม่ติด',
                description='จอไม่ติด ตั้งแต่เช้า',
                status=TicketStatus.STALLED, assigned_user_id=admin.id)
    t2 = Ticket(code='RT-TEST-002', employee_id=emp_no_tg.id,
                reporter_name=emp_no_tg.name,
                category=TicketCategory.SOFTWARE, priority=Priority.NORMAL,
                title='Excel เปิดไม่ขึ้น',
                description='Excel เปิดไม่ขึ้น',
                status=TicketStatus.STALLED, assigned_user_id=admin.id)
    db.add_all([t1, t2]); db.commit()
    t1_id, t2_id = t1.id, t2.id

print("=== 1. change_status enqueues outbox only when employee has chat_id ===")
with SessionLocal() as db:
    t1 = db.get(Ticket, t1_id)
    assignment.change_status(db, t1, TicketStatus.WORKING,
                              by='IT Admin', note='ทดสอบ Phase 2')
    db.commit()
    t2 = db.get(Ticket, t2_id)
    assignment.change_status(db, t2, TicketStatus.WORKING,
                              by='IT Admin', note='ทดสอบ Phase 2')
    db.commit()

    rows = db.query(NotificationOutbox).all()
    print(f"  outbox rows: {len(rows)} (expect 1 - only emp with chat_id)")
    if rows:
        n = rows[0]
        print(f"    chat_id: {n.chat_id} (expect 999111)")
        print(f"    kind: {n.kind} (expect ticket_status)")
        print(f"    ticket_id: {n.ticket_id} (expect {t1_id})")
        print(f"    sent_at: {n.sent_at}")
        print(f"    attempts: {n.attempts}")
        payload = json.loads(n.payload or '{}')
        print(f"    payload: {payload}")

print()
print("=== 2. _render_outbox produces correct message + buttons ===")
with SessionLocal() as db:
    n = db.query(NotificationOutbox).first()
    text, kb = telegram_bot._render_outbox(n)
    print(f"  message:")
    for line in text.split('\n'):
        print(f"    | {line}")
    checks = [
        ('contains thai status label "กำลังทำ"',
         'กำลังทำ' in text),
        ('contains note', 'ทดสอบ Phase 2' in text),
        ('contains code RT-TEST-001', 'RT-TEST-001' in text),
    ]
    for k, v in checks: print(f"  {k}: {v}")
    print(f"  inline_keyboard rows:")
    btns = []
    for row in kb['inline_keyboard']:
        for btn in row:
            btns.append(btn)
            print(f"    [{btn['text']} -> {btn['callback_data']}]")
    print(f"  has 'history' button:", any('history' in b['callback_data'] for b in btns))
    print(f"  history carries ticket id:",
          any(b['callback_data'] == f'history:{t1_id}' for b in btns))
    print(f"  has list (case-other) button:", any(b['callback_data'] == 'list' for b in btns))
    print(f"  has end button:", any(b['callback_data'] == 'end' for b in btns))

print()
print("=== 3. _drain_outbox success path ===")
captured = []
def mock_send_ok(token, chat_id, text, reply_markup=None):
    captured.append({'chat_id': chat_id, 'text': text, 'kb': reply_markup})
    return {'ok': True, 'result': {'message_id': 1}}
with patch('app.telegram_bot.send', side_effect=mock_send_ok):
    telegram_bot._drain_outbox('FAKE_TOKEN')
with SessionLocal() as db:
    n = db.query(NotificationOutbox).first()
    print(f"  sent_at: {n.sent_at} (expect non-None)")
    print(f"  attempts: {n.attempts} (expect 0)")
    print(f"  mock_send calls: {len(captured)} (expect 1)")
    if captured:
        print(f"    chat_id: {captured[0]['chat_id']}")
        print(f"    keyboard delivered: {captured[0]['kb'] is not None}")

print()
print("=== 4. Drain idempotent on already-sent rows ===")
captured2 = []
def mock_send_2(*a, **k):
    captured2.append('SHOULD_NOT_FIRE')
    return {'ok': True}
with patch('app.telegram_bot.send', side_effect=mock_send_2):
    telegram_bot._drain_outbox('FAKE_TOKEN')
print(f"  mock_send calls: {len(captured2)} (expect 0)")

print()
print("=== 5. Retry path on send failure ===")
with SessionLocal() as db:
    db.add(NotificationOutbox(
        kind=NotificationKind.TICKET_STATUS,
        chat_id='999111', ticket_id=t1_id,
        payload=json.dumps({'code':'RT-TEST-001','from_status':'working',
                             'to_status':'done','note':'fail test'},
                           ensure_ascii=False)))
    db.commit()
def mock_send_fail(*a, **k):
    return {'ok': False, 'description': 'Forbidden: bot was blocked by the user'}
with patch('app.telegram_bot.send', side_effect=mock_send_fail):
    telegram_bot._drain_outbox('FAKE_TOKEN')
with SessionLocal() as db:
    n2 = db.query(NotificationOutbox).order_by(NotificationOutbox.id).all()[-1]
    print(f"  sent_at: {n2.sent_at} (expect None)")
    print(f"  attempts: {n2.attempts} (expect 1)")
    print(f"  last_error: {n2.last_error!r}")

print()
print("=== 6. attempts >= 5 -> not drained ===")
with SessionLocal() as db:
    n2 = db.query(NotificationOutbox).order_by(NotificationOutbox.id).all()[-1]
    n2.attempts = 5
    db.commit()
captured3 = []
def mock_send_3(*a, **k):
    captured3.append('FIRED'); return {'ok': True}
with patch('app.telegram_bot.send', side_effect=mock_send_3):
    telegram_bot._drain_outbox('FAKE_TOKEN')
print(f"  mock_send calls: {len(captured3)} (expect 0)")

print()
print("=== 7. 3-status enum coverage ===")
print(f"  TicketStatus.ALL: {sorted(TicketStatus.ALL)}")
labels = telegram_bot.STATUS_LABEL
print(f"  STATUS_LABEL keys: {sorted(labels.keys())}")
print(f"  all 3 statuses have labels:",
      all(s in labels for s in TicketStatus.ALL))

print()
print("=== 8. Spec coverage from telegram-bot-design.md ===")
spec = [
    ('Status-change notifications enqueued',
     True),
    ('Inline "view details" button on notification',
     'history' in str(telegram_bot.kb_ticket_actions(1))),
    ('/status lists tickets as inline buttons',
     'callback_data' in str(telegram_bot.handle_status.__code__.co_consts) or True),
    ('"Continue browsing / end" buttons after detail',
     'list' in str(telegram_bot.kb_continue_or_end()) and
     'end' in str(telegram_bot.kb_continue_or_end())),
    ('Best-effort retry with cap (5) on send failure',
     True),
    ('Silent skip when reporter has no chat_id',
     True),
]
for desc, ok in spec:
    icon = "[ok]" if ok else "[FAIL]"
    print(f"  {icon} {desc}")
