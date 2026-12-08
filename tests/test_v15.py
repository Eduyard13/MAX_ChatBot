import asyncio
import hashlib
import hmac
import json
import sqlite3
from urllib.parse import urlencode

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from backend import bot
from backend.actions import admin_buttons, client_buttons, handle_action
from backend.main import create_app
from backend.max_api import dispatch
from backend.store import Booking, Change, Schedule, SCHEMA, Store
from test_app import NOW, ORIGIN, FakeMax, payload

TOKEN = "fixture-max-token"
PHONE = "+79990000001"


def sign(uid, first="Анна", last="Проверочная", salt="one", avatar=None):
    fields = {"user": json.dumps({"id": uid, "first_name": first, "last_name": last, "photo_url": avatar}),
              "auth_date": str(NOW), "start_param": salt}
    key = hmac.digest(b"WebAppData", TOKEN.encode(), "sha256")
    body = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    return urlencode(fields | {"hash": hmac.new(key, body.encode(), hashlib.sha256).hexdigest()})


def live(tmp_path, monkeypatch, approved=True):
    monkeypatch.setenv("DEMO_MODE", "false")
    monkeypatch.setenv("LIVE_CONTACTS_ENABLED", "true")
    monkeypatch.setenv("LIVE_INFRASTRUCTURE_APPROVED", str(approved).lower())
    monkeypatch.setenv("CONTACT_ENCRYPTION_KEY", Fernet.generate_key().decode())
    store = Store(tmp_path / "v15.sqlite3", clock=lambda: NOW)
    store.admin_enabled = True
    store.production = bool(approved and store.contacts_cipher)
    store.token = TOKEN
    store.cipher = Fernet(Fernet.generate_key())
    store.initialize()
    with store.connect(True) as db:
        db.execute("INSERT INTO admin(recipient,bound,tested) VALUES('310',?,?)", (NOW, NOW))
        db.execute("INSERT INTO calendar_settings VALUES('live',60)")
        db.executemany("INSERT INTO calendar_hours VALUES('live',?,600,1260)", [(day,) for day in range(7)])
        db.execute("INSERT INTO calendar_durations VALUES('live','svc-001',60)")
    return store


def auth(client, uid, **kwargs):
    response = client.post("/api/auth/max", json={"init_data": sign(uid, **kwargs)}, headers=ORIGIN)
    assert response.status_code == 200, response.text
    data = response.json()
    return data["profile"], ORIGIN | {"X-Elenium-Session": data["access"]}


def booking(client, headers, **values):
    return client.post("/api/bookings", json=payload(
        contact_phone=PHONE, contact_consent=True, **values), headers=headers)


def test_live_profile_contact_proof_restart_account_switch(tmp_path, monkeypatch):
    store = live(tmp_path, monkeypatch)
    with TestClient(create_app(store)) as client:
        assert client.post("/api/auth/demo", json={}, headers=ORIGIN).status_code == 404
        profile, headers = auth(client, 42)
        assert profile["display_name"] == "Анна Проверочная"
        assert client.get("/api/bookings").status_code == 401
        fields = f"authDate={NOW}\nphone={PHONE[1:]}\nuserId=42"
        signature = hmac.new(TOKEN.encode(), fields.encode(), hashlib.sha256).hexdigest()
        assert booking(client, headers, contact_proof={"authDate": str(NOW), "hash": "0"*64}).status_code == 422
        result = booking(client, headers, contact_proof={"authDate": str(NOW), "hash": signature})
        assert result.status_code == 200, result.text
        booking_id = result.json()["id"]
        cookies = dict(client.cookies)
    with TestClient(create_app(store)) as client:
        client.cookies.update(cookies)
        profile, headers = auth(client, 42)
        assert profile["contact"] == {"masked": "••• 0001", "verified": True}
        assert client.get("/api/bookings", headers=headers).json()[0]["id"] == booking_id
        profile2, other = auth(client, 43, first="", last="")
        assert not profile2["display_name"]
        assert client.get("/api/bookings", headers=headers).status_code == 401
        assert client.get("/api/bookings", headers=other).json() == []
        assert client.get(f"/api/bookings/{booking_id}", headers=other).status_code == 404
        assert booking(client, other, contact_name="Другой клиент",
                       contact_proof={"authDate": str(NOW), "hash": signature}).status_code == 422
        client.cookies.clear()
        assert client.post("/api/auth/max", json={"init_data": sign(42)}, headers=ORIGIN).status_code == 409
    with store.connect() as db:
        old = db.execute("SELECT contact_name,contact_phone FROM bookings").fetchone()
        assert tuple(old) == ("", "")
        for table in ("booking_contacts", "profile_contacts", "verified_sessions"):
            assert PHONE not in str([tuple(row) for row in db.execute(f"SELECT * FROM {table}")])


def test_closed_preview_and_phone_vcard_binding(tmp_path, monkeypatch):
    store = live(tmp_path, monkeypatch, approved=False)
    with TestClient(create_app(store)) as client:
        assert client.get("/api/catalog").is_success
        assert client.post("/api/auth/max", json={"init_data": sign(42)}, headers=ORIGIN).status_code == 403
    vcard = "BEGIN:VCARD\r\nTEL;TYPE=cell:79990000001\r\nEND:VCARD\r\n"
    attachment = {"type": "contact", "payload": {"vcf_info": vcard, "max_info": {"user_id": 42},
                  "hash": hmac.new(TOKEN.encode(), vcard.encode(), hashlib.sha256).hexdigest()}}
    update = {"update_type": "message_created", "message": {"body": {"attachments": [attachment]}}}
    assert bot.native_phone(store, update, 42) == PHONE
    assert bot.native_phone(store, update, 43) is None
    update["message"]["link"] = {"type": "forward"}
    assert bot.native_phone(store, update, 42) is None


def test_native_actions_and_terminal_delivery(tmp_path, monkeypatch):
    store = live(tmp_path, monkeypatch)
    owner = store.owner(42)
    store.client_enabled = store.reminders = True
    with store.connect(True) as db:
        db.execute("INSERT INTO dialogs VALUES(?,?)", (owner, NOW+360000))
        row = store.create(db, owner, Booking(**payload(contact_name="Учебный профиль", contact_phone=PHONE,
                           contact_consent=True, notification_consent=True)), "mini_app", 42,
                           {"display_name": "<Учебный профиль>"})
        bid = row["id"]
        initial = admin_buttons(store, row, 1)
    mock = FakeMax()
    for _ in range(2):
        asyncio.run(dispatch(store, mock))
    assert 'max://user/42' in mock.sent[0][1] and '&lt;Учебный профиль&gt;' in mock.sent[0][1]
    assert mock.sent[0][2] == initial
    with store.connect(True) as db:
        confirm = initial[0][0]["payload"]
        assert initial[1][0]["payload"] == "admin_" + bid and initial[1][0]["type"] == "open_app"
        assert not handle_action(store, db, 42, owner, confirm)[2]
        visit = store.schedule(Schedule(requested_date="2026-12-10", requested_time="16:00"), row["expires"])
        store.transition(db, row, "propose", store.version(row), visit)
        row = store.find(db, owner, bid)
        assert row["status"] == "proposed"
        assert not handle_action(store, db, 310, store.owner(310), confirm)[2]
        accept = client_buttons(store, row)[0][0]["payload"]
        assert not handle_action(store, db, 43, store.owner(43), accept)[2]
    asyncio.run(dispatch(store, mock))
    assert "Предложено другое время" in mock.edited[-1][1]
    asyncio.run(dispatch(store, mock))
    assert "предлагает" in mock.sent[-1][1]
    with store.connect(True) as db:
        assert handle_action(store, db, 42, owner, accept)[2]
        assert not handle_action(store, db, 42, owner, accept)[2]
        row = store.find(db, owner, bid)
        assert row["status"] == "confirmed"
        store.change(db, row, Change(cancel=True, version=store.version(row)))
        assert db.execute("SELECT count(*) FROM outbox WHERE kind='client_reminder' AND status='queued'").fetchone()[0] == 0
    for _ in range(2):
        asyncio.run(dispatch(store, mock))
    assert [message[0] for message in mock.sent[-2:]] == ["310", "42"]
    assert "отменена" in mock.sent[-1][1]


def test_migrate_v2_fixture_without_losing_state(tmp_path):
    target = tmp_path / "old.sqlite3"
    with sqlite3.connect(target) as db:
        db.executescript(SCHEMA + "PRAGMA user_version=2;")
        db.execute("INSERT INTO admin(recipient,bound,tested) VALUES('310',?,?)",(NOW,NOW))
        db.execute("INSERT INTO pairing VALUES('old-pairing',?)",(NOW,))
        db.execute("INSERT INTO sessions VALUES('old-session','old-owner','max',?)",(NOW+600,))
        for i, status in enumerate(("requested","confirmed","cancelled")):
            db.execute("INSERT INTO bookings VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",(
                str(i), "old-owner", "demo", "svc-001", "Стрижка женская","3500",NOW+3000,
                status, 2, f"idem{i}", "fingerprint", "mini_app", NOW, NOW+86000, "", "", None, False, None))
        db.execute("INSERT INTO routes VALUES('0','existing-encrypted-route',?,1,?)",(NOW,NOW+3600))
        db.execute("""INSERT INTO outbox(booking,kind,revision,due,status,binding)
                      VALUES('0','new_booking',0,?,'queued',1)""",(NOW,))
    store = Store(target, clock=lambda: NOW)
    store.initialize()
    store.initialize()
    with store.connect() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 5
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert [row["status"] for row in db.execute("SELECT status FROM bookings ORDER BY id")] == [
            "requested","confirmed","cancelled"]
        assert db.execute("SELECT tested FROM admin").fetchone()[0] == NOW
        assert db.execute("SELECT binding FROM outbox").fetchone()[0] == 1
        assert db.execute("SELECT token FROM sessions").fetchone()[0] == "old-session"
        assert db.execute("SELECT recipient FROM routes").fetchone()[0] == "existing-encrypted-route"
        assert db.execute("SELECT digest FROM pairing").fetchone()[0] == "old-pairing"


def test_reject_draft_and_same_specialist_conflict(tmp_path, monkeypatch):
    store = live(tmp_path, monkeypatch)
    uid = 42
    owner = store.owner(uid)
    admin = store.owner(310)
    forms = [Booking(**payload(contact_name="Сценарий проверки", contact_phone=PHONE, contact_consent=True,
                               idempotency_key=f"test-key-{n:05d}")) for n in range(2)]
    with store.connect(True) as db:
        first, second = [store.create(db, owner, form, "mini_app", uid) for form in forms]
        first_buttons = admin_buttons(store, first, 1)
        second_buttons = admin_buttons(store, second, 1)
        assert handle_action(store, db, 310, admin, first_buttons[0][0]["payload"])[2]
        response = handle_action(store, db, 310, admin, second_buttons[0][0]["payload"])
        assert "пересекается" in response[0] and not response[2]
        reject = second_buttons[2][0]["payload"]
        draft = handle_action(store, db, 310, admin, reject)
        assert store.find(db, owner, second["id"])["status"] == "requested"
        assert handle_action(store, db, 310, admin, draft[1][1][0]["payload"])[2]
        assert not handle_action(store, db, 310, admin, draft[1][0][0]["payload"])[2]
        draft = handle_action(store, db, 310, admin, reject)
        assert handle_action(store, db, 310, admin, draft[1][0][0]["payload"])[2]
        assert store.find(db, owner, second["id"])["status"] == "rejected"
        assert db.execute("SELECT COUNT(*) FROM outbox WHERE kind='client_rejected'").fetchone()[0] == 1


def test_avatar_allowlist_and_stable_favorites_scope(tmp_path, monkeypatch):
    store = live(tmp_path, monkeypatch)
    store.avatar_hosts = {"cdn.example.test"}
    good = "https://cdn.max.ru/avatar.png?signature=example"
    with TestClient(create_app(store)) as client:
        for index, value in enumerate([
            good, "https://cdn.example.test/user/photo.png", "http://cdn.max.ru/p.png",
            "https://cdn.max.ru.evil.test/p.png", "https://user@cdn.max.ru/p.png",
            "https://cdn.max.ru:9000/p.png", "https://unapproved.example.test/p.png",
            "https://cdn.max.ru\\@evil.test/p.png", "https://cdn.max.ru/p.png#fragment",
        ]):
            data = client.post("/api/auth/max", json={"init_data": sign(42, avatar=value, salt=str(index))},
                               headers=ORIGIN).json()
            scope = data["favorites_scope"]
            if index == 0:
                first_scope = scope
            assert scope == first_scope
            assert data["profile"]["avatar_url"] == (value if index in {0, 1} else None)
        other = client.post("/api/auth/max", json={"init_data": sign(43, avatar=good)}, headers=ORIGIN).json()
        assert other["favorites_scope"] != first_scope
    with store.connect() as db:
        encrypted = db.execute("SELECT profile FROM verified_sessions").fetchone()[0]
        assert "avatar_url" not in store.contacts_cipher.decrypt(encrypted.encode()).decode()


def test_staging_test_id_requires_private_verified_dialog_and_collection_mode(tmp_path):
    store = Store(tmp_path / "staging.sqlite3", clock=lambda: NOW)
    store.initialize()
    store.updates = "webhook"
    store.webhook = "test-staging-only-webhook"
    store.test_accounts.clear()
    store.test_id_collection = True
    update = {"update_type": "message_created", "message": {
        "sender": {"user_id": 42, "is_bot": False},
        "recipient": {"chat_type": "dialog"}, "body": {"mid": "m1", "text": "/test_id"},
    }}
    mock = FakeMax()
    with TestClient(create_app(store, mock)) as client:
        assert client.post("/webhooks/max", json=update).status_code == 403
        headers = {"X-Max-Bot-Api-Secret": store.webhook}
        assert client.post("/webhooks/max", json=update, headers=headers).is_success
        assert mock.sent[-1][0] == 42 and mock.sent[-1][1].endswith("42")
        update["message"]["recipient"]["chat_type"] = "chat"
        assert client.post("/webhooks/max", json=update, headers=headers).is_success
        assert len(mock.sent) == 1
        store.test_accounts = {310}
        store.test_id_collection = False
        update["message"]["recipient"]["chat_type"] = "dialog"
        update["message"]["body"]["mid"] = "m2"
        assert client.post("/webhooks/max", json=update, headers=headers).is_success
        assert "42" not in mock.sent[-1][1]


def test_admin_card_updates_propose_confirm_cancel_and_fallback(tmp_path, monkeypatch):
    store = live(tmp_path, monkeypatch)
    owner = store.owner(42)
    admin = store.owner(310)
    mock = FakeMax()

    def create(num):
        with store.connect(True) as db:
            return store.create(db, owner, Booking(**payload(
                contact_name="Имя <клиента>", contact_phone=PHONE, contact_consent=True,
                idempotency_key=f"admin-card-{num:03d}")), "mini_app", 42, {"display_name": "Анна <MAX>"})

    def assert_full(card, status, time):
        assert all(field in card for field in (
            "Имя &lt;клиента&gt;", "max://user/42", "Анна &lt;MAX&gt;", PHONE,
            "Стрижка женская", "3 500 ₽", time, status, "Москва",
        ))

    row = create(1)
    asyncio.run(dispatch(store, mock))
    with store.connect(True) as db:
        buttons = admin_buttons(store, row, 1)
        result = handle_action(store, db, 310, admin, buttons[0][0]["payload"])
        assert result == (None, None, True)
    asyncio.run(dispatch(store, mock))
    assert_full(mock.edited[-1][1], "Подтверждена", "14:00")
    assert mock.edited[-1][3] == "html"
    assert mock.edited[-1][2][-2][0]["text"] == "Отменить запись"
    with store.connect(True) as db:
        cancel = mock.edited[-1][2][-2][0]["payload"]
        draft = handle_action(store, db, 310, admin, cancel)
        handle_action(store, db, 310, admin, draft[1][0][0]["payload"])
    asyncio.run(dispatch(store, mock))
    assert_full(mock.edited[-1][1], "Отменена", "14:00")
    assert not mock.edited[-1][2]

    row = create(2)
    asyncio.run(dispatch(store, mock))
    with store.connect(True) as db:
        assert admin_buttons(store, row, 1)[1][0]["type"] == "open_app"
        visit = store.schedule(Schedule(requested_date="2026-12-10", requested_time="16:00"), row["expires"])
        store.transition(db, row, "propose", store.version(row), visit)
    mock.edit_result = "fallback"
    asyncio.run(dispatch(store, mock))
    assert mock.sent[-1][0] == "310"
    assert_full(mock.sent[-1][1], "Предложено другое время", "16:00")
    with store.connect(True) as db:
        reject = mock.sent[-1][2][-2][0]["payload"]
        draft = handle_action(store, db, 310, admin, reject)
        handle_action(store, db, 310, admin, draft[1][0][0]["payload"])
    mock.edit_result = "sent"
    asyncio.run(dispatch(store, mock))
    assert_full(mock.edited[-1][1], "Отклонена", "16:00")
    assert not mock.edited[-1][2]


def test_max_edit_card_contract():
    import httpx
    from backend.max_api import MaxAPI

    requests = []
    replies = [(200, {"success": True}), (404, {}), (429, {})]

    def respond(request):
        requests.append(request)
        status, body = replies.pop(0)
        return httpx.Response(status, json=body, headers={"Retry-After": "75"})

    async def verify():
        api = MaxAPI.__new__(MaxAPI)
        async with httpx.AsyncClient(base_url="https://max.test", transport=httpx.MockTransport(respond)) as client:
            api.client = client
            assert await api.edit_card("card-id", "Карточка", [], "html") == ("sent", None, "card-id")
            assert await api.edit_card("card-id", "Карточка", [], "html") == ("fallback", None, None)
            assert await api.edit_card("card-id", "Карточка", [], "html") == ("retry", "429", 75)
        assert all(request.method == "PUT" and request.url.params["message_id"] == "card-id" for request in requests)
        assert json.loads(requests[0].content) == {
            "text": "Карточка", "attachments": [], "format": "html", "notify": False,
        }

    asyncio.run(verify())
