import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

ROOT = Path(__file__).resolve().parents[1]
MOSCOW = ZoneInfo("Europe/Moscow")
TTL = 7 * 86400
SLOTS = [f"{hour:02}:00" for hour in range(10, 21, 2)]
CATALOG, STUDIO, MEDIA = [
    json.loads((ROOT / "data" / f"{name}.json").read_text())
    for name in ("catalog", "studio", "media")
]
SERVICES = {item["id"]: item for item in CATALOG["services"]}
CATEGORIES = {item["id"]: item for item in CATALOG["categories"]}
if len(SERVICES) != len(CATALOG["services"]) or len(CATEGORIES) != len(CATALOG["categories"]):
    raise ValueError("Duplicate catalog ID")
for item in SERVICES.values():
    amount = item["price_rub"]
    if item["category_id"] not in CATEGORIES or (amount is not None and (type(amount) is not int or amount < 0)):
        raise ValueError("Invalid catalog service")
    item["display_price"] = (
        f"{amount:,}".replace(",", " ") + " ₽"
        if amount is not None and item["price_status"] == "listed" else "Стоимость уточняется"
    )


def flag(name, default="false"):
    return os.getenv(name, default).lower() == "true"


def fail(status, code, message):
    raise HTTPException(status, {"code": code, "message": message})


class Schedule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requested_date: str | None = Field(default=None, max_length=10)
    requested_time: str | None = Field(default=None, max_length=5)
    flexible: bool = False


class ContactProof(BaseModel):
    model_config = ConfigDict(extra="forbid")
    authDate: str = Field(max_length=16)
    hash: str = Field(max_length=64)


class Booking(Schedule):
    service_id: str = Field(max_length=32)
    idempotency_key: str = Field(min_length=12, max_length=80)
    notification_consent: bool = False
    contact_consent: bool = False
    contact_name: str | None = Field(default=None, max_length=80)
    contact_phone: str | None = Field(default=None, max_length=30)
    contact_proof: ContactProof | None = None


class Change(Schedule):
    cancel: bool = False


SCHEMA = """
CREATE TABLE IF NOT EXISTS bookings (
 id TEXT PRIMARY KEY, owner TEXT NOT NULL, mode TEXT NOT NULL, service_id TEXT NOT NULL,
 service_name TEXT NOT NULL, price TEXT NOT NULL, requested_at INTEGER, status TEXT NOT NULL,
 revision INTEGER NOT NULL DEFAULT 1, idem TEXT NOT NULL, fingerprint TEXT NOT NULL,
 source TEXT NOT NULL, created INTEGER NOT NULL, expires INTEGER NOT NULL,
 contact_name TEXT NOT NULL, contact_phone TEXT NOT NULL, contact_consent_at INTEGER,
 contact_verified INTEGER NOT NULL DEFAULT 0,
 consent_version INTEGER, UNIQUE(owner,mode,idem));
CREATE TABLE IF NOT EXISTS sessions (
 token TEXT PRIMARY KEY, owner TEXT NOT NULL, kind TEXT NOT NULL, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS seen (
 key TEXT PRIMARY KEY, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS admin (
 id INTEGER PRIMARY KEY AUTOINCREMENT, recipient TEXT NOT NULL, bound INTEGER NOT NULL,
 revoked INTEGER, tested INTEGER);
CREATE UNIQUE INDEX IF NOT EXISTS one_admin ON admin((1)) WHERE revoked IS NULL;
CREATE TABLE IF NOT EXISTS pairing (
 digest TEXT PRIMARY KEY, consumed INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS pairs_limit (scope TEXT PRIMARY KEY, count INTEGER, expires INTEGER);
CREATE TABLE IF NOT EXISTS dialogs (owner TEXT PRIMARY KEY, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS routes (
 booking TEXT PRIMARY KEY REFERENCES bookings(id) ON DELETE CASCADE,
 recipient TEXT NOT NULL, consent_at INTEGER NOT NULL, consent_version INTEGER NOT NULL,
 expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS outbox (
 id INTEGER PRIMARY KEY AUTOINCREMENT, booking TEXT NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
 kind TEXT NOT NULL, revision INTEGER NOT NULL, due INTEGER NOT NULL, status TEXT NOT NULL,
 binding INTEGER REFERENCES admin(id), attempts INTEGER NOT NULL DEFAULT 0, lease INTEGER,
 message_id TEXT, error TEXT, sent_at INTEGER, UNIQUE(booking,kind,revision));
CREATE TABLE IF NOT EXISTS dialogs_draft (
 owner TEXT PRIMARY KEY, nonce TEXT NOT NULL, data TEXT NOT NULL, expires INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS due_jobs ON outbox(status,due);
PRAGMA user_version=1;
"""


class Store:
    def __init__(self, path=None, clock=time.time):
        self.path = Path(path or os.getenv("DB_PATH", ROOT / "state" / "elenium.sqlite3"))
        self.clock = clock
        self.demo = flag("DEMO_MODE", "true")
        self.mode = "demo" if self.demo else "live"
        self.token = os.getenv("MAX_BOT_TOKEN", "")
        self.updates = os.getenv("MAX_UPDATES_MODE", "off")
        self.admin_enabled = flag("ADMIN_NOTIFICATIONS_ENABLED")
        self.client_enabled = flag("CLIENT_NOTIFICATIONS_ENABLED")
        self.reminders = flag("CLIENT_REMINDERS_ENABLED")
        self.lead = int(os.getenv("CLIENT_REMINDER_LEAD_MINUTES", "180")) * 60
        self.origin = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")
        self.secret = os.getenv("SESSION_SECRET", "")
        self.webhook = os.getenv("MAX_WEBHOOK_SECRET", "")
        key = os.getenv("CLIENT_ROUTING_KEY", "")
        self.cipher = Fernet(key.encode()) if key else None
        if not 60 <= self.lead <= 86400 or self.updates not in {"off", "webhook"}:
            raise ValueError("Invalid notification configuration")
        if self.updates == "webhook" and (
            not self.token or len(self.secret) < 32 or len(self.webhook) < 16
            or not self.origin.startswith("https://")
        ):
            raise ValueError("Webhook requires MAX credentials, stable secrets and HTTPS")
        if (self.admin_enabled or self.client_enabled or self.reminders) and self.updates != "webhook":
            raise ValueError("Notification delivery requires MAX webhook")
        if (self.client_enabled or self.reminders) and not self.cipher:
            raise ValueError("Notification delivery requires CLIENT_ROUTING_KEY")
        if not self.demo and not (self.admin_enabled and flag("LIVE_CONTACTS_ENABLED")):
            raise ValueError("Live contacts require explicit authorization and admin delivery")

    def now(self):
        return int(self.clock())

    @contextmanager
    def connect(self, write=False):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            with db:
                yield db
        finally:
            db.close()

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(bookings)")}
            if "contact_verified" not in columns:
                db.execute("ALTER TABLE bookings ADD COLUMN contact_verified INTEGER NOT NULL DEFAULT 0")
            db.execute("PRAGMA user_version=2")
            if not self.secret:
                db.execute("CREATE TABLE IF NOT EXISTS local_settings (name TEXT PRIMARY KEY, value TEXT NOT NULL)")
                db.execute("INSERT OR IGNORE INTO local_settings VALUES('demo_session_secret',?)",
                           (secrets.token_urlsafe(32),))
                self.secret = db.execute("SELECT value FROM local_settings WHERE name='demo_session_secret'").fetchone()[0]

    def digest(self, scope, value):
        return hmac.new(self.secret.encode(), f"{self.mode}:{scope}:{value}".encode(), hashlib.sha256).hexdigest()

    def owner(self, uid):
        return self.digest("max", uid)

    def clean(self, db):
        for table in ("bookings", "sessions", "seen", "dialogs", "routes", "dialogs_draft", "pairs_limit"):
            db.execute(f"DELETE FROM {table} WHERE expires<=?", (self.now(),))

    def limit(self, db, scope, count, duration):
        now = self.now()
        row = db.execute("SELECT * FROM pairs_limit WHERE scope=?", (scope,)).fetchone()
        if row and row["expires"] > now:
            if row["count"] >= count:
                fail(429, "rate_limit", "Слишком много попыток. Попробуйте позже.")
            db.execute("UPDATE pairs_limit SET count=count+1 WHERE scope=?", (scope,))
        else:
            db.execute("INSERT OR REPLACE INTO pairs_limit VALUES(?,1,?)", (scope, now + duration))

    def validate_init(self, raw):
        if not self.token:
            fail(503, "max_off", "Подключение MAX ещё не настроено.")
        try:
            pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True, max_num_fields=25)
            values = dict(pairs)
            if len(values) != len(pairs) or re.search(r"%(?![0-9a-fA-F]{2})", raw):
                raise ValueError
            signature = values.pop("hash")
            payload = "\n".join(f"{key}={value}" for key, value in sorted(values.items()))
            secret = hmac.digest(b"WebAppData", self.token.encode(), "sha256")
            expected = hmac.new(secret, payload.encode(), hashlib.sha256).hexdigest()
            uid = json.loads(values["user"])["id"]
            age = self.now() - int(values["auth_date"])
            if type(uid) is not int or uid <= 0 or not -30 <= age <= 600 or not hmac.compare_digest(expected, signature):
                raise ValueError
            return uid, signature
        except (ValueError, KeyError, TypeError):
            fail(401, "invalid_max", "Не удалось проверить вход через MAX.")

    def session(self, db, owner, kind):
        token = secrets.token_urlsafe(32)
        db.execute("INSERT INTO sessions VALUES(?,?,?,?)",
                   (self.digest("session", token), owner, kind, self.now() + 86400))
        return token

    def schedule(self, form, expires):
        if form.flexible and not (form.requested_date or form.requested_time):
            return None
        try:
            value = f"{form.requested_date}T{form.requested_time}"
            dt = datetime.strptime(value, "%Y-%m-%dT%H:%M").replace(tzinfo=MOSCOW)
            if dt.strftime("%Y-%m-%dT%H:%M") != value or form.flexible:
                raise ValueError
            now = datetime.fromtimestamp(self.now(), MOSCOW)
            if dt <= now or dt.timestamp() >= expires - 3600:
                raise ValueError
            if self.demo and (form.requested_time not in SLOTS or dt.date() > now.date() + timedelta(days=6)):
                raise ValueError
            return int(dt.timestamp())
        except ValueError:
            fail(422, "invalid_schedule", "Выберите допустимые будущие дату и время по Москве.")

    def enqueue(self, db, bid, kind, revision, due, status, binding=None, error=None):
        db.execute("""INSERT OR IGNORE INTO outbox(booking,kind,revision,due,status,binding,error)
                      VALUES(?,?,?,?,?,?,?)""", (bid, kind, revision, due, status, binding, error))

    def reminder(self, db, bid, revision, visit, route):
        if visit is None:
            return
        now = self.now()
        remaining = visit - now
        due = visit - self.lead if remaining > self.lead else now + remaining // 2
        status = "queued" if self.reminders and route else "disabled"
        error = None
        if remaining <= 120:
            status, error = "skipped", "too_close"
        self.enqueue(db, bid, "client_reminder", revision, due, status, error=error)

    def create(self, db, owner, form, source, uid=None):
        now = self.now()
        service = SERVICES.get(form.service_id)
        if not service:
            fail(422, "unknown_service", "Выберите услугу из каталога.")
        fingerprint = self.digest("booking", form.model_dump_json())
        existing = db.execute("SELECT * FROM bookings WHERE owner=? AND mode=? AND idem=? AND expires>?",
                              (owner, self.mode, form.idempotency_key, now)).fetchone()
        if existing:
            if existing["fingerprint"] != fingerprint:
                fail(409, "idempotency_conflict", "Данные повторной заявки отличаются.")
            return existing
        bid = secrets.token_hex(8)
        expires = now + TTL
        visit = self.schedule(form, expires)
        binding = db.execute("SELECT * FROM admin WHERE revoked IS NULL").fetchone()
        verified = False
        if self.demo:
            if form.contact_proof or form.contact_name is not None or form.contact_phone is not None or form.contact_consent:
                fail(422, "demo_contacts", "В демо используются только тестовые контакты.")
            name, phone = "Тестовый клиент", "Демонстрационный контакт — без реального номера"
        else:
            if not uid or not binding or not binding["tested"]:
                fail(503, "live_unconfigured", "Приём заявок временно недоступен.")
            name = " ".join((form.contact_name or "").split())
            raw = form.contact_phone or ""
            phone = re.sub(r"[ ()-]", "", raw)
            if not form.contact_consent or not name or not re.fullmatch(r"\+[1-9][0-9]{7,14}", phone):
                fail(422, "invalid_contact", "Укажите имя и телефон в международном формате и подтвердите согласие.")
            if form.contact_proof:
                proof = form.contact_proof
                fields = f"authDate={proof.authDate}\nphone={phone[1:]}\nuserId={uid}"
                expected = hmac.new(self.token.encode(), fields.encode(), hashlib.sha256).hexdigest()
                verified = (proof.authDate.isascii() and proof.authDate.isdecimal()
                            and -30 <= now - int(proof.authDate) <= 600
                            and hmac.compare_digest(expected.encode(), proof.hash.encode()))
                if not verified:
                    fail(422, "invalid_contact_proof", "Не удалось проверить номер MAX. Введите его вручную.")
        self.limit(db, f"booking:{owner}", 8, 86400)
        if self.admin_enabled:
            self.limit(db, f"delivery:{self.mode}", 20, 3600)
        db.execute("""INSERT INTO bookings(id,owner,mode,service_id,service_name,price,requested_at,status,revision,
                    idem,fingerprint,source,created,expires,contact_name,contact_phone,contact_consent_at,
                    consent_version,contact_verified) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                   (bid, owner, self.mode, service["id"], service["name"], service["display_price"], visit,
                    "requested", 1, form.idempotency_key, fingerprint, source, now, expires,
                    name, phone, now if not self.demo else None, 1 if not self.demo else None, verified))
        admin_status = "queued" if self.admin_enabled and binding and binding["tested"] else (
            "unconfigured" if self.admin_enabled else "disabled")
        self.enqueue(db, bid, "new_booking", 0, now, admin_status, binding["id"] if binding else None)
        route = bool(form.notification_consent and uid and self.cipher
                     and (self.client_enabled or self.reminders)
                     and db.execute("SELECT 1 FROM dialogs WHERE owner=? AND expires>?", (owner, now)).fetchone())
        if route:
            db.execute("INSERT INTO routes VALUES(?,?,?,?,?)",
                       (bid, self.cipher.encrypt(str(uid).encode()).decode(), now, 1, expires))
        self.enqueue(db, bid, "client_received", 0, now, "queued" if route and self.client_enabled else "disabled")
        self.reminder(db, bid, 1, visit, route)
        return self.find(db, owner, bid)

    def find(self, db, owner, bid):
        row = db.execute("SELECT * FROM bookings WHERE id=? AND owner=? AND mode=? AND expires>?",
                         (bid, owner, self.mode, self.now())).fetchone()
        if not row:
            fail(404, "not_found", "Заявка не найдена.")
        return row

    def change(self, db, row, form):
        if row["status"] == "cancelled" or (row["requested_at"] and row["requested_at"] <= self.now()):
            fail(409, "inactive", "Эту заявку уже нельзя изменить.")
        if form.cancel:
            db.execute("UPDATE bookings SET status='cancelled' WHERE id=?", (row["id"],))
            db.execute("DELETE FROM routes WHERE booking=?", (row["id"],))
        else:
            visit = self.schedule(form, row["expires"])
            if visit == row["requested_at"]:
                return row
            db.execute("UPDATE bookings SET requested_at=?, status='requested', revision=revision+1 WHERE id=?",
                       (visit, row["id"]))
            route = db.execute("SELECT 1 FROM routes WHERE booking=?", (row["id"],)).fetchone()
            self.reminder(db, row["id"], row["revision"] + 1, visit, route)
        db.execute("""UPDATE outbox SET status='superseded' WHERE booking=? AND status='queued'
                      AND kind!='new_booking' AND (? OR kind IN ('client_reminder','client_confirmed')
                      AND revision<=?)""", (row["id"], form.cancel, row["revision"]))
        return self.find(db, row["owner"], row["id"])

    def revoke_route(self, db, owner):
        clause = "SELECT id FROM bookings WHERE owner=? AND mode=?"
        args = (owner, self.mode)
        db.execute(f"DELETE FROM routes WHERE booking IN ({clause})", args)
        db.execute(f"""UPDATE outbox SET status='superseded' WHERE booking IN ({clause})
                      AND kind!='new_booking' AND status='queued'""", args)

    def confirm(self, db, bid, revision):
        now = self.now()
        changed = db.execute("""UPDATE bookings SET status='confirmed' WHERE id=? AND mode=? AND revision=?
                               AND expires>? AND requested_at>? AND status='requested'""",
                             (bid, self.mode, revision, now, now))
        if not changed.rowcount:
            return False
        route = db.execute("SELECT 1 FROM routes WHERE booking=?", (bid,)).fetchone()
        self.enqueue(db, bid, "client_confirmed", revision, now,
                     "queued" if route and self.client_enabled else "disabled")
        return True

    def public(self, db, row):
        job = db.execute("""SELECT status FROM outbox WHERE booking=? AND kind='client_received'""",
                         (row["id"],)).fetchone()
        route = db.execute("SELECT 1 FROM routes WHERE booking=?", (row["id"],)).fetchone()
        return {key: row[key] for key in ("id", "status", "service_id", "service_name", "price", "revision")} | {
            "requested_at": datetime.fromtimestamp(row["requested_at"], MOSCOW).isoformat() if row["requested_at"] else None,
            "notifications": job["status"] if route and job else "unavailable",
        }
