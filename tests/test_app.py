import asyncio
import hashlib
import hmac
import json
from datetime import datetime
from urllib.parse import urlencode

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from backend import bot
from backend.main import create_app
from backend.max_api import dispatch
from backend.store import Booking, Change, MOSCOW, Store

NOW = int(datetime(2026, 12, 8, 8, tzinfo=MOSCOW).timestamp())
ORIGIN = {"Origin": "http://testserver"}


def payload(**changes):
    return {"service_id": "svc-001", "requested_date": "2026-12-09", "requested_time": "14:00",
            "idempotency_key": "test-key-00001", **changes}


def configured(tmp_path):
    store = Store(tmp_path / "test.sqlite3", clock=lambda: NOW)
    store.initialize()
    return store


def test_catalog_and_http_lifecycle(tmp_path):
    store = configured(tmp_path)
    with TestClient(create_app(store)) as client:
        catalog = client.get("/api/catalog").json()
        assert len(catalog["services"]) == 32
        assert len(catalog["categories"]) == 16
        conflict = next(item for item in catalog["services"] if item["price_status"] == "conflict")
        assert conflict["display_price"] == "Стоимость уточняется"
        assert client.post("/api/auth/demo", json={}).status_code == 403
        assert client.post("/api/auth/demo", json={}, headers=ORIGIN).is_success
        assert client.post("/api/bookings", json=payload(requested_date="2026-12-07"), headers=ORIGIN).status_code == 422
        assert client.post("/api/bookings", json=payload(contact_phone="+79990000000"), headers=ORIGIN).status_code == 422
        first = client.post("/api/bookings", json=payload(), headers=ORIGIN)
        assert first.is_success, first.text
        row = first.json()
        bid = row["id"]
        assert row["price"] == "3 500 ₽" and row["status"] == "requested"
        assert client.post("/api/bookings", json=payload(), headers=ORIGIN).json()["id"] == bid
        assert client.post("/api/bookings", json=payload(requested_time="16:00"), headers=ORIGIN).status_code == 409
        with TestClient(create_app(Store(store.path, clock=store.clock))) as stranger:
            stranger.post("/api/auth/demo", json={}, headers=ORIGIN)
            assert stranger.get(f"/api/bookings/{bid}").status_code == 404
        assert client.patch(f"/api/bookings/{bid}", json={"requested_date":"2026-12-09","requested_time":"16:00"}, headers=ORIGIN).json()["revision"] == 2
        assert client.patch(f"/api/bookings/{bid}", json={"cancel":True}, headers=ORIGIN).json()["status"] == "cancelled"
        cookies = dict(client.cookies)
    with TestClient(create_app(Store(store.path, clock=store.clock))) as restarted:
        restarted.cookies.update(cookies)
        assert restarted.get("/api/bookings").json()[0]["id"] == bid


def test_max_signature_and_replay(tmp_path):
    store = configured(tmp_path)
    store.token = "test-token"
    fields = {"user":json.dumps({"id":12345}), "auth_date":str(NOW)}
    def sign(values):
        signed = "\n".join(f"{key}={value}" for key,value in sorted(values.items()))
        secret = hmac.digest(b"WebAppData", b"test-token", "sha256")
        return urlencode(values | {"hash":hmac.new(secret,signed.encode(),hashlib.sha256).hexdigest()})
    with TestClient(create_app(store)) as client:
        for raw in (sign(fields) + "&user=x", sign(fields | {"auth_date":str(NOW-601)}), sign(fields)+"0"):
            assert client.post("/api/auth/max", json={"init_data":raw}, headers=ORIGIN).status_code == 401
        raw = sign(fields)
        assert client.post("/api/auth/max", json={"init_data":raw}, headers=ORIGIN).is_success
        client.cookies.clear()
        assert client.post("/api/auth/max", json={"init_data":raw}, headers=ORIGIN).status_code == 409


class FakeMax:
    def __init__(self):
        self.sent = []
        self.edited = []
        self.edit_result = "sent"
        self.result = ("sent", None, "mock-id")

    async def send(self, uid, message, keyboard=None, *, format=None):
        self.sent.append((uid,message,keyboard))
        return self.result

    async def edit_card(self, message_id, text, buttons, markup):
        self.edited.append((message_id, text, buttons, markup))
        return self.edit_result, None, message_id if self.edit_result == "sent" else None


def test_queue_receipt_confirm_reschedule_and_cancel(tmp_path):
    clock = [NOW]
    store = Store(tmp_path / "test.sqlite3", clock=lambda: clock[0])
    store.initialize()
    store.admin_enabled = store.client_enabled = store.reminders = True
    store.cipher = Fernet(Fernet.generate_key())
    uid = 42
    owner = store.owner(uid)
    with store.connect(True) as db:
        db.execute("INSERT INTO admin(recipient,bound,tested) VALUES('310',?,?)", (NOW,NOW))
        db.execute("INSERT INTO dialogs VALUES(?,?)", (owner,NOW+360000))
        form = Booking(**payload(notification_consent=True))
        row = store.create(db,owner,form,"mini_app",uid)
        bid = row["id"]
        assert store.create(db,owner,form,"mini_app",uid)["id"] == bid
        assert db.execute("SELECT due FROM outbox WHERE kind='client_reminder'").fetchone()[0] == row["requested_at"]-10800
        assert db.execute("SELECT recipient FROM routes").fetchone()[0] != "42"
    api = FakeMax()
    asyncio.run(dispatch(store,api))
    asyncio.run(dispatch(store,api))
    assert [(item[0]) for item in api.sent] == ["310","42"]
    assert all(value in api.sent[0][1] for value in ("ТЕСТОВАЯ", "3 500 ₽", "14:00", "Тестовый клиент", bid))
    with store.connect(True) as db:
        assert store.confirm(db,bid,1)
        assert not store.confirm(db,bid,1)
    asyncio.run(dispatch(store,api))
    assert "Подтверждена" in api.edited[-1][1]
    asyncio.run(dispatch(store,api))
    assert "подтверждено" in api.sent[-1][1]
    with store.connect(True) as db:
        moved = store.change(db,store.find(db,owner,bid),Change(requested_date="2026-12-09",requested_time="16:00"))
        assert moved["revision"] == 2 and moved["status"] == "requested"
        assert not store.confirm(db,bid,1)
    for _ in range(2):
        asyncio.run(dispatch(store,api))  # Both parties receive the move.
    clock[0] = moved["requested_at"] - 10800
    asyncio.run(dispatch(store,api))
    assert "16:00" in api.sent[-1][1] and "ожидает согласования" in api.sent[-1][1]
    with store.connect(True) as db:
        store.change(db,store.find(db,owner,bid),Change(cancel=True))
    for _ in range(3):
        asyncio.run(dispatch(store,api))
    assert len(api.sent) == 8
    assert "отменена" in api.sent[-1][1]



def test_bot_shared_store_and_binding(tmp_path, monkeypatch):
    store = configured(tmp_path)
    admin_code = "test-only" * 4
    monkeypatch.setenv("ADMIN_PAIRING_CODE",admin_code)
    def event(text="", payload=None, uid=42, group=False):
        event.count+=1
        user={"user_id":uid,"is_bot":False}
        message={"sender":user,"recipient":{"chat_type":"chat" if group else "dialog"},"body":{"mid":str(event.count),"text":text}}
        return {"update_type":"message_created","message":message} if payload is None else {
            "update_type":"message_callback","message":message,
            "callback":{"callback_id":str(event.count),"user":user,"payload":payload}}
    event.count=0
    with store.connect(True) as db:
        assert bot.handle(store,db,event("/admin_bind "+admin_code,uid=310,group=True)) is None
        assert "привязан" in bot.handle(store,db,event("/admin_bind "+admin_code,uid=310))[2]
        assert "недоступна" in bot.handle(store,db,event("/admin_bind "+admin_code,uid=311))[2]
        result=bot.handle(store,db,event("/book"))
        def choose(result, suffix):
            key=next(button["payload"] for row in result[3] for button in row
                     if (button.get("payload") or "").partition(":")[2]==suffix or button.get("payload")==suffix)
            update=event(payload=key)
            return bot.handle(store,db,update),update
        for suffix in ("book_in_chat","cuts","svc-001","2026-12-09","14:00","no","submit"):
            result,update=choose(result,suffix)
        assert "Ожидает" in result[2] or "ожидает" in result[2]
        assert bot.handle(store,db,update) is None
        row=db.execute("SELECT * FROM bookings").fetchone()
        assert row["owner"]==store.owner(42) and row["source"]=="bot"
        assert db.execute("SELECT count(*) FROM outbox WHERE kind='new_booking'").fetchone()[0]==1


def test_retry_unknown_and_restart(tmp_path):
    clock = [NOW]
    path = tmp_path / "persistent.sqlite3"
    store = Store(path, clock=lambda: clock[0])
    store.initialize()
    store.admin_enabled = True
    with store.connect(True) as db:
        db.execute("INSERT INTO admin(recipient,bound,tested) VALUES('310',?,?)", (NOW,NOW))
        row = store.create(db, "guest", Booking(**payload()), "mini_app")
    fake = FakeMax()
    fake.result = ("retry", "429", 75)
    asyncio.run(dispatch(store,fake))
    with store.connect() as db:
        job = db.execute("SELECT * FROM outbox WHERE kind='new_booking'").fetchone()
        assert job["due"] == NOW + 75 and job["attempts"] == 1
    clock[0] += 76
    restarted = Store(path, clock=lambda: clock[0])
    restarted.initialize()
    restarted.admin_enabled = True
    fake.result = ("delivery_unknown", "transport", None)
    asyncio.run(dispatch(restarted,fake))
    clock[0] += 600
    asyncio.run(dispatch(restarted,fake))
    assert len(fake.sent) == 2
    with restarted.connect() as db:
        assert restarted.find(db,"guest",row["id"])["status"] == "requested"
        assert db.execute("SELECT status FROM outbox WHERE kind='new_booking'").fetchone()[0] == "delivery_unknown"


def test_webhook_secret_and_stop(tmp_path):
    store = configured(tmp_path)
    store.updates = "webhook"
    store.test_accounts = {42}
    store.webhook = "test-webhook-secret"
    store.cipher = Fernet(Fernet.generate_key())
    store.client_enabled = True
    uid = 42
    owner = store.owner(uid)
    with store.connect(True) as db:
        db.execute("INSERT INTO dialogs VALUES(?,?)",(owner,NOW+360000))
        row = store.create(db,owner,Booking(**payload(notification_consent=True)),"mini_app",uid)
    fake = FakeMax()
    event = {"update_type":"bot_stopped","timestamp":NOW,"user":{"user_id":uid,"is_bot":False}}
    with TestClient(create_app(store,fake)) as client:
        assert client.post("/webhooks/max",json=event).status_code==403
        assert client.post("/webhooks/max",json=event,headers={"X-Max-Bot-Api-Secret":store.webhook}).is_success
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM routes WHERE booking=?",(row["id"],)).fetchone()[0]==0
