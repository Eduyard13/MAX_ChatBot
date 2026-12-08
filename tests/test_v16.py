import hashlib
import hmac
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend import bot
from backend.calendar import availability
from backend.main import create_app
from backend.migration import SCHEMA_V3
from backend.store import Booking, SCHEMA, SERVICES, Schedule, Store
from test_app import NOW, ORIGIN, payload
from test_v15 import PHONE, TOKEN, auth, live, sign

DAY = date(2026, 12, 9)


def create(store, db, n, time="14:00", service="svc-001"):
    return store.create(db, store.owner(42 + n), Booking(**payload(
        idempotency_key=f"request-{n:05d}", requested_time=time, service_id=service,
        contact_name="Проверочный профиль", contact_phone=PHONE, contact_consent=True)), "mini_app", 42 + n)


def test_calendar_rules_and_legacy_unknown(tmp_path, monkeypatch):
    store = live(tmp_path, monkeypatch)
    with store.connect(True) as db:
        db.execute("UPDATE calendar_settings SET step=30 WHERE mode='live'")
        db.execute("DELETE FROM calendar_hours WHERE weekday=?", (DAY.weekday(),))
        db.executemany("INSERT INTO calendar_hours VALUES('live',?,?,?)",
                       [(DAY.weekday(), 600, 720), (DAY.weekday(), 780, 1140)])
        db.execute("INSERT INTO calendar_exceptions(mode,day,kind,start,end) VALUES('live',?,'closed',900,930)",
                   (DAY.isoformat(),))
        times = availability(db, "live", SERVICES["svc-001"], DAY, NOW)["times"]
        assert {"10:00", "11:00", "13:00", "14:00", "15:30", "18:00"}.issubset(times)
        assert not {"11:30", "12:00", "14:30", "15:00", "18:30"}.intersection(times)
        unknown = availability(db, "live", SERVICES["svc-002"], DAY, NOW)
        assert unknown["state"] == "request"
        row = create(store, db, 1)
        db.execute("UPDATE bookings SET status='confirmed',duration=NULL WHERE id=?", (row["id"],))
        assert not availability(db, "live", SERVICES["svc-001"], DAY, NOW)["times"]


def test_atomic_overlap_and_adjacent_appointments(tmp_path, monkeypatch):
    store = live(tmp_path, monkeypatch)
    with store.connect(True) as db:
        db.execute("UPDATE calendar_settings SET step=30 WHERE mode='live'")
        first = create(store, db, 1)
        overlap = create(store, db, 2, "14:30")
        adjacent = create(store, db, 3, "15:30")

    def confirm(row):
        try:
            with store.connect(True) as db:
                current = store.find(db, row["owner"], row["id"])
                return store.transition(db, current, "confirm", store.version(current), minutes=90)["status"]
        except HTTPException as error:
            return error.detail["code"]

    with ThreadPoolExecutor(max_workers=2) as threads:
        # Either request can win; only one overlapping interval commits.
        assert sorted(threads.map(confirm, [first, overlap])) == ["confirmed", "occupied"]
    with store.connect(True) as db:
        confirmed = db.execute("SELECT id FROM bookings WHERE status='confirmed'").fetchone()[0]
        if confirmed == overlap["id"]:
            current = store.find(db, overlap["owner"], overlap["id"])
            store.transition(db, current, "admin_cancel", store.version(current))
            current = store.find(db, first["owner"], first["id"])
            store.transition(db, current, "confirm", store.version(current), minutes=90)
    assert confirm(adjacent) == "confirmed"


def test_proposal_hold_decline_revalidate_and_accept(tmp_path, monkeypatch):
    store = live(tmp_path, monkeypatch)
    with store.connect(True) as db:
        row = create(store, db, 1)
        row = store.transition(db, row, "confirm", store.version(row), minutes=60)
        old = row["requested_at"]
        target = store.schedule(Schedule(requested_date=DAY.isoformat(), requested_time="16:00"), row["expires"])
        row = store.transition(db, row, "propose", store.version(row), target)
        assert row["held_start"] == old
        assert "14:00" not in availability(db, "live", SERVICES["svc-001"], DAY, NOW)["times"]
        row = store.transition(db, row, "request_other", store.version(row))
        assert row["status"] == "confirmed" and row["requested_at"] == old and row["held_start"] is None
        row = store.transition(db, row, "propose", store.version(row), target)
        db.execute("INSERT INTO calendar_exceptions(mode,day,kind,start,end) VALUES('live',?,'busy',960,1020)",
                   (DAY.isoformat(),))
        try:
            store.transition(db, row, "accept", store.version(row))
        except HTTPException as error:
            assert error.status_code == 409
        else:
            raise AssertionError("Closed proposal was accepted")
        db.execute("DELETE FROM calendar_exceptions")
        row = store.transition(db, row, "accept", store.version(row))
        assert row["status"] == "confirmed" and row["held_start"] is None and row["requested_at"] == target
        assert "14:00" in availability(db, "live", SERVICES["svc-001"], DAY, NOW)["times"]
        row = store.transition(db, row, "admin_cancel", store.version(row))
        assert "16:00" in availability(db, "live", SERVICES["svc-001"], DAY, NOW)["times"]


def test_administrator_roles_and_live_settings(tmp_path, monkeypatch):
    store = live(tmp_path, monkeypatch)
    with store.connect(True) as db:
        row = create(store, db, 1)
    with TestClient(create_app(store)) as customer, TestClient(create_app(store)) as admin:
        _, customer_headers = auth(customer, 43)
        assert customer.get("/api/admin/bookings", headers=customer_headers).status_code == 403
        assert customer.get(f"/api/admin/bookings/{row['id']}", headers=customer_headers | {"X-Role": "admin"}).status_code == 403
        response = admin.post("/api/auth/max", json={"init_data": sign(310)}, headers=ORIGIN)
        assert response.json()["role"] == "admin"
        headers = ORIGIN | {"X-Elenium-Session": response.json()["access"]}
        card = admin.get(f"/api/admin/bookings/{row['id']}", headers=headers).json()
        assert card["phone"] == PHONE
        response = admin.post("/api/admin/calendar/exception", headers=headers,
                              json={"day": DAY.isoformat(), "kind": "closed", "start": 840, "end": 900})
        assert response.is_success
        assert "14:00" not in customer.get("/api/availability", params={
            "date": DAY.isoformat(), "service_id": "svc-001",
        }).json()["times"]
        response = admin.post(f"/api/admin/bookings/{row['id']}", headers=headers,
                              json={"action": "confirm", "version": 1})
        assert response.status_code == 409
        exceptions = admin.get("/api/admin/calendar", headers=headers).json()["exceptions"]
        assert admin.request("DELETE", f"/api/admin/calendar/exception/{exceptions[0]['id']}",
                             headers=headers, json={}).is_success
        assert admin.post(f"/api/admin/bookings/{row['id']}", headers=headers,
                          json={"action": "confirm", "version": 1}).json()["status"] == "confirmed"
        with store.connect(True) as db:
            db.execute("UPDATE admin SET revoked=?", (NOW,))
        assert admin.get("/api/admin/bookings", headers=headers).status_code == 403


def test_profile_phone_immediate_save_and_replay(tmp_path, monkeypatch):
    store = live(tmp_path, monkeypatch)
    with TestClient(create_app(store)) as client:
        _, headers = auth(client, 42)
        stamp = str(NOW * 1000)
        proof = hmac.new(TOKEN.encode(), f"authDate={stamp}\nphone={PHONE[1:]}\nuserId=42".encode(),
                         hashlib.sha256).hexdigest()
        body = {"phone": PHONE, "proof": {"authDate": stamp, "hash": proof}}
        assert client.post("/api/profile/contact", headers=headers, json=body).json()["contact"]["verified"]
        assert client.post("/api/profile/contact", headers=headers, json=body).status_code == 409
        store.clock = lambda: NOW + 601
        assert client.post("/api/bookings", headers=headers, json=payload(
            use_saved_contact=True, contact_consent=True)).is_success


def test_v3_migration_preserves_tables_and_pending_queue(tmp_path):
    path = tmp_path / "v3.sqlite3"
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA)
        db.execute("ALTER TABLE bookings ADD COLUMN action_version INTEGER")
        db.execute("ALTER TABLE bookings ADD COLUMN previous_visit INTEGER")
        for statement in SCHEMA_V3:
            db.execute(statement)
        db.execute("PRAGMA user_version=3")
        db.execute("INSERT INTO admin(recipient,bound,tested) VALUES('310',?,?)", (NOW, NOW))
        db.execute("INSERT INTO pairing VALUES('fixture-use',?)", (NOW,))
        db.execute("INSERT INTO sessions VALUES('token','owner','max',?)", (NOW+3600,))
        db.execute("INSERT INTO verified_sessions VALUES('token','opaque','launch')")
        db.execute("""INSERT INTO bookings(id,owner,mode,service_id,service_name,price,requested_at,status,
                   revision,idem,fingerprint,source,created,expires,contact_name,contact_phone)
                   VALUES('booking','owner','live','svc-001','Sample','3500',?,'confirmed',1,
                   'idem','fingerprint','mini_app',?,?,'','')""", (NOW+3600, NOW, NOW+86400))
        db.execute("INSERT INTO booking_contacts VALUES('booking','encrypted')")
        db.execute("INSERT INTO routes VALUES('booking','route',?,1,?)", (NOW,NOW+3600))
        db.execute("INSERT INTO outbox(booking,kind,revision,due,status,binding) VALUES('booking','new_booking',0,?,'queued',1)", (NOW,))
    store = Store(path, clock=lambda: NOW)
    store.initialize()
    store.initialize()
    with store.connect() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 5
        for table in ["admin", "pairing", "sessions", "verified_sessions", "bookings", "booking_contacts", "routes", "outbox"]:
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 1
        assert db.execute("SELECT tested FROM admin").fetchone()[0] == NOW
        assert db.execute("SELECT status FROM outbox").fetchone()[0] == "queued"
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_chat_phone_exchange_only_after_opt_in(tmp_path, monkeypatch):
    store = live(tmp_path, monkeypatch)
    user = {"user_id": 42, "first_name": "Проверка", "is_bot": False}
    recipient = {"chat_type": "dialog"}
    vcard = "BEGIN:VCARD\r\nTEL;TYPE=cell:79990000001\r\nEND:VCARD\r\n"
    signature = hmac.new(TOKEN.encode(), vcard.encode(), hashlib.sha256).hexdigest()

    def shared(mid, claimed_uid):
        return {"update_type": "message_created", "message": {
            "sender": user, "recipient": recipient, "body": {"mid": mid, "attachments": [{
                "type": "contact", "payload": {"vcf_info": vcard, "hash": signature,
                                                "max_info": {"user_id": claimed_uid}},
            }]}}}

    owner = store.owner(42)
    with store.connect(True) as db:
        bot.handle(store, db, shared("pre-consent", 42))
        assert store.contact_status(db, owner) is None
        response = bot.handle(store, db, {
            "update_type": "message_callback", "message": {"recipient": recipient},
            "callback": {"callback_id": "consent", "user": user, "payload": "save_profile_phone"},
        })
        assert response[3][0][0]["type"] == "request_contact"
        bot.handle(store, db, shared("wrong-sender", 99))
        assert store.contact_status(db, owner) is None
        assert bot.handle(store, db, shared("own", 42))[3][0][0]["payload"] == "profile"
        assert store.contact_status(db, owner) == {"masked": "••• 0001", "verified": True}
        assert not db.execute("SELECT 1 FROM contact_exchanges").fetchone()


def test_manual_booking_is_confirmed_blocks_calendar_and_has_no_recipient(tmp_path, monkeypatch):
    store = live(tmp_path, monkeypatch)
    with TestClient(create_app(store)) as customer, TestClient(create_app(store)) as admin:
        _, customer_headers = auth(customer, 42)
        response = admin.post("/api/auth/max", json={"init_data": sign(310)}, headers=ORIGIN)
        headers = ORIGIN | {"X-Elenium-Session": response.json()["access"]}
        body = {"service_id": "svc-001", "name": "Проверка", "phone": PHONE, "comment": "Комментарий",
                "requested_date": DAY.isoformat(), "requested_time": "14:00", "minutes": 90,
                "idempotency_key": "manual-booking-test", "price_rub": 4100}
        assert customer.post("/api/admin/bookings", json=body, headers=customer_headers).status_code == 403
        created = admin.post("/api/admin/bookings", json=body, headers=headers)
        assert created.is_success, created.text
        card = created.json()
        assert (card["status"], card["price"], card["comment"], card["phone"]) == (
            "confirmed", "4 100 ₽", "Комментарий", PHONE,
        )
        assert admin.post("/api/admin/bookings", json=body, headers=headers).json()["id"] == card["id"]
        assert admin.post("/api/admin/bookings", json=body | {"idempotency_key": "manual-booking-other",
                          "requested_time": "15:00"}, headers=headers).status_code == 409
        assert customer.get("/api/bookings", headers=customer_headers).json() == []
    with store.connect() as db:
        assert not db.execute("SELECT 1 FROM outbox").fetchone()
        assert not db.execute("SELECT 1 FROM routes").fetchone()
        assert not db.execute("SELECT contact_phone FROM bookings").fetchone()[0]


def test_profile_permissions_required_and_reused(tmp_path, monkeypatch):
    store = live(tmp_path, monkeypatch)
    store.client_enabled = store.reminders = True
    owner = store.owner(42)
    with store.connect(True) as db:
        db.execute("INSERT INTO dialogs VALUES(?,?)", (owner, NOW+3600))
    with TestClient(create_app(store)) as client:
        _, headers = auth(client, 42)
        assert client.post("/api/profile/contact", headers=headers, json={"phone": PHONE}).is_success
        body = payload(use_saved_contact=True, use_profile_preferences=True)
        assert client.post("/api/bookings", json=body, headers=headers).status_code == 422
        assert client.post("/api/profile/preferences", json={"contact": True, "notifications": True},
                           headers=headers).json() == {"contact": True, "notifications": True}
        response = client.post("/api/bookings", json=body, headers=headers)
        assert response.is_success and response.json()["notifications"] == "queued"
        assert client.post("/api/bookings", json=body, headers=headers).json()["id"] == response.json()["id"]
        assert client.post("/api/profile/preferences", json={"notifications": False},
                           headers=headers).json()["notifications"] is False
    with store.connect() as db:
        assert not db.execute("SELECT 1 FROM routes").fetchone()


def test_declined_reschedule_notifies_about_kept_visit_and_reminder(tmp_path, monkeypatch):
    from backend.max_api import render

    store = live(tmp_path, monkeypatch)
    store.client_enabled = store.reminders = True
    owner = store.owner(43)
    with store.connect(True) as db:
        db.execute("INSERT INTO dialogs VALUES(?,?)", (owner, NOW+3600))
        form = Booking(**payload(contact_name="Проверка", contact_phone=PHONE, contact_consent=True, notification_consent=True))
        row = store.create(db, owner, form, "mini_app", 43)
        row = store.transition(db, row, "confirm", store.version(row), minutes=60)
        old = row["requested_at"]
        target = store.schedule(Schedule(requested_date=DAY.isoformat(), requested_time="16:00"), row["expires"])
        row = store.transition(db, row, "propose", store.version(row), target)
        current_reminder = db.execute("SELECT * FROM outbox WHERE kind='client_reminder' ORDER BY id DESC").fetchone()
        assert current_reminder["due"] == old - 10800
        db.execute("UPDATE outbox SET status='sent' WHERE id=?", (current_reminder["id"],))
        row = store.transition(db, row, "request_other", store.version(row))
        job = db.execute("SELECT * FROM outbox WHERE kind='client_original_retained'").fetchone()
        message, _, _ = render(store, row, job, {})
        assert "остаётся в силе" in message and "09.12.2026 в 14:00" in message
        assert row["status"] == "confirmed"
        assert db.execute("SELECT error FROM outbox WHERE kind='client_reminder' ORDER BY id DESC").fetchone()[0] == "same_visit_already_sent"
        row = store.transition(db, row, "propose", store.version(row), target)
        row = store.transition(db, row, "accept", store.version(row))
        assert db.execute("SELECT due FROM outbox WHERE kind='client_reminder' AND status='queued'").fetchone()[0] == target - 10800
        store.transition(db, row, "cancel", store.version(row))
        assert not db.execute("SELECT 1 FROM outbox WHERE kind='client_reminder' AND status='queued'").fetchone()


def test_v4_consent_migration_copies_existing_permissions_only(tmp_path, monkeypatch):
    store = live(tmp_path, monkeypatch)
    owner = store.owner(42)
    with store.connect(True) as db:
        db.execute("INSERT INTO dialogs VALUES(?,?)", (owner, NOW+3600))
        store.client_enabled = True
        form = Booking(**payload(contact_name="Проверка", contact_phone=PHONE,
                                 contact_consent=True, notification_consent=True))
        store.create(db, owner, form, "mini_app", 42)
        db.execute("DROP TABLE profile_permissions")
        db.execute("PRAGMA user_version=4")
    store.initialize()
    store.initialize()
    with store.connect() as db:
        assert store.preferences(db, owner) == {"contact": True, "notifications": True}
        assert store.preferences(db, store.owner(43)) == {"contact": False, "notifications": False}
        assert db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 3
