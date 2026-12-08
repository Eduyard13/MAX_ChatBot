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
from urllib.parse import parse_qsl, urlsplit
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .calendar import duration_for, interval_available
from .migration import migrate, migrate_contacts, seal, unseal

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
    use_saved_contact: bool = False
    use_profile_preferences: bool = False
    contact_name: str | None = Field(default=None, max_length=80)
    contact_phone: str | None = Field(default=None, max_length=30)
    contact_proof: ContactProof | None = None


class Change(Schedule):
    cancel: bool = False
    action: str | None = Field(default=None, pattern="^(accept|request_other)$")
    version: int | None = Field(default=None, ge=1)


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
        contact_key = os.getenv("CONTACT_ENCRYPTION_KEY", "")
        self.contacts_cipher = Fernet(contact_key.encode()) if contact_key else None
        self.horizon = int(os.getenv("LIVE_BOOKING_HORIZON_DAYS", "30"))
        self.retention = int(os.getenv("LIVE_RETENTION_DAYS", "60"))
        if not 1 <= self.horizon < self.retention <= 365:
            raise ValueError("Invalid live horizon or retention")
        self.production = bool(not self.demo and self.admin_enabled and self.contacts_cipher
                               and flag("LIVE_CONTACTS_ENABLED") and flag("LIVE_INFRASTRUCTURE_APPROVED"))
        self.avatar_hosts = {value.strip().lower() for value in os.getenv("MAX_AVATAR_HOSTS", "").split(",")
                             if re.fullmatch(r"[a-z0-9.-]+", value.strip().lower())}
        test_accounts = os.getenv("TEST_MAX_USER_IDS", "").strip()
        self.test_id_collection = test_accounts == "collect"
        self.test_accounts = {int(value) for value in test_accounts.split(",")
                              if value.strip().isascii() and value.strip().isdecimal()}

    def can_book(self, uid=None):
        if self.demo:
            return self.updates == "off" or uid in self.test_accounts
        return bool(self.production and uid)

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
        with self.connect(write=True) as db:
            migrate(db)
            migrate_contacts(db, self.contacts_cipher)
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
        for table in ("bookings", "sessions", "seen", "dialogs", "routes", "dialogs_draft", "pairs_limit", "profile_contacts", "admin_drafts", "contact_exchanges"):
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
            pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True, max_num_fields=25, errors="strict")
            values = dict(pairs)
            if len(values) != len(pairs) or re.search(r"%(?![0-9a-fA-F]{2})", raw):
                raise ValueError
            signature = values.pop("hash")
            payload = "\n".join(f"{key}={value}" for key, value in sorted(values.items()))
            secret = hmac.digest(b"WebAppData", self.token.encode(), "sha256")
            expected = hmac.new(secret, payload.encode(), hashlib.sha256).hexdigest()
            user = json.loads(values["user"])
            uid = user["id"]
            age = self.now() - int(values["auth_date"])
            if type(uid) is not int or uid <= 0 or not -30 <= age <= 600 or not hmac.compare_digest(expected.encode(), signature.encode()):
                raise ValueError
            avatar = self.avatar_url(user.get("photo_url"))
            return uid, signature, self.profile(user) | {
                "avatar_url": avatar,
                "avatar_status": "available" if avatar else "blocked_source" if user.get("photo_url") else "not_provided",
            }
        except (ValueError, KeyError, TypeError):
            fail(401, "invalid_max", "Не удалось проверить вход через MAX.")

    def avatar_url(self, value):
        if not isinstance(value, str) or not 1 <= len(value) <= 2048:
            return None
        if any(ord(char) <= 32 or ord(char) == 127 for char in value) or "\\" in value:
            return None
        try:
            url = urlsplit(value)
            host = url.hostname or ""
            allowed = host == "max.ru" or host.endswith(".max.ru") or host in self.avatar_hosts
            if (url.scheme == "https" and allowed and url.username is None and url.password is None
                    and url.port in (None, 443) and url.path.startswith("/") and not url.fragment):
                return value
        except ValueError:
            pass
        return None

    @staticmethod
    def profile(user):
        def clean(field):
            value = user.get(field)
            return " ".join(value.split())[:80] if isinstance(value, str) else ""
        first, last = clean("first_name"), clean("last_name")
        name = " ".join(filter(None, (first, last))) or clean("name")
        return {"display_name": name[:80], "first_name": first, "last_name": last}

    def contact_status(self, db, owner):
        row = db.execute("SELECT payload FROM profile_contacts WHERE owner=? AND expires>?",
                         (owner, self.now())).fetchone()
        contact = unseal(self.contacts_cipher, row["payload"]) if row else None
        return {"masked": "••• " + contact["phone"][-4:], "verified": contact["verified"]} if contact else None

    def save_contact(self, db, owner, phone, verified):
        db.execute("INSERT OR REPLACE INTO profile_contacts VALUES(?,?,?)",
                   (owner, seal(self.contacts_cipher, {"phone": phone, "verified": verified}),
                    self.now() + self.retention * 86400))

    def remove_contact(self, db, owner):
        db.execute("DELETE FROM profile_contacts WHERE owner=?", (owner,))
        db.execute("""DELETE FROM booking_contacts WHERE booking IN
                      (SELECT id FROM bookings WHERE owner=? AND mode='live')""", (owner,))

    def verify_phone(self, raw, proof, uid):
        phone = re.sub(r"[ ()-]", "", raw or "")
        if not re.fullmatch(r"\+[1-9][0-9]{7,14}", phone):
            fail(422, "invalid_contact", "Укажите телефон в международном формате.")
        if proof:
            fields = f"authDate={proof.authDate}\nphone={phone[1:]}\nuserId={uid}"
            expected = hmac.new(self.token.encode(), fields.encode(), hashlib.sha256).hexdigest()
            stamp = proof.authDate
            if (not stamp.isascii() or not stamp.isdecimal()
                    or not hmac.compare_digest(expected.encode(), proof.hash.encode())):
                fail(422, "invalid_contact_proof", "Подпись номера MAX не подтверждена.")
            seconds = int(stamp) // 1000 if len(stamp) == 13 else int(stamp)
            if not -30 <= self.now() - seconds <= 600:
                fail(422, "expired_contact_proof", "Срок подтверждения истёк. Запросите номер ещё раз.")
        return phone, proof is not None

    def record_phone_proof(self, db, uid, proof):
        if not proof:
            return
        fingerprint = self.digest("contact_proof", f"{uid}:{proof.hash}")
        if not db.execute("INSERT OR IGNORE INTO seen VALUES(?,?)", (fingerprint, self.now() + 660)).rowcount:
            fail(409, "contact_replay", "Подтверждение уже использовано. Выберите сохранённый номер.")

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
            if not self.demo and dt.date() > now.date() + timedelta(days=self.horizon):
                raise ValueError
            if self.demo and dt.date() > now.date() + timedelta(days=6):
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

    def preferences(self, db, owner):
        row = db.execute("SELECT * FROM profile_permissions WHERE owner=?", (owner,)).fetchone()
        return {"contact": bool(row and row["contact_at"]), "notifications": bool(row and row["notifications_at"])}

    def set_preferences(self, db, owner, *, contact=None, notifications=None, uid=None):
        db.execute("INSERT OR IGNORE INTO profile_permissions(owner) VALUES(?)", (owner,))
        if contact is not None:
            db.execute("UPDATE profile_permissions SET contact_at=? WHERE owner=?",
                       (self.now() if contact else None, owner))
        if notifications is not None:
            db.execute("UPDATE profile_permissions SET notifications_at=? WHERE owner=?",
                       (self.now() if notifications else None, owner))
            if not notifications:
                self.revoke_route(db, owner)
            elif uid and self.cipher and db.execute(
                    "SELECT 1 FROM dialogs WHERE owner=? AND expires>?", (owner, self.now())).fetchone():
                now = self.now()
                for row in db.execute("""SELECT * FROM bookings WHERE owner=? AND mode=? AND expires>?
                                         AND status IN ('requested','confirmed','proposed')""",
                                      (owner, self.mode, now)).fetchall():
                    visit = row["held_start"] or row["requested_at"]
                    if visit and visit <= now:
                        continue
                    db.execute("INSERT OR IGNORE INTO routes VALUES(?,?,?,?,?)",
                               (row["id"], self.cipher.encrypt(str(uid).encode()).decode(), now, 1, row["expires"]))
                    if self.reminders and visit and visit > now + 120 and (row["status"] != "proposed" or row["held_start"]):
                        due = visit - self.lead if visit - now > self.lead else now + (visit - now) // 2
                        db.execute("""UPDATE outbox SET status='queued',due=?,error=NULL WHERE booking=?
                                      AND kind='client_reminder' AND revision=? AND status IN ('disabled','superseded')""",
                                   (due, row["id"], row["revision"]))
                        self.reminder(db, row["id"], row["revision"], visit, True)
        return self.preferences(db, owner)

    def prior_request(self, db, owner, key, fingerprint):
        existing = db.execute("SELECT * FROM bookings WHERE owner=? AND mode=? AND idem=? AND expires>?",
                              (owner, self.mode, key, self.now())).fetchone()
        if existing and existing["fingerprint"] != fingerprint:
            fail(409, "idempotency_conflict", "Данные повторной заявки отличаются.")
        return existing

    def create_manual(self, db, admin, form):
        service = SERVICES.get(form.service_id)
        if not service:
            fail(422, "unknown_service", "Выберите услугу из каталога.")
        owner = self.digest("manual_owner", admin)
        fingerprint = self.digest("manual_booking", form.model_dump_json())
        existing = self.prior_request(db, owner, form.idempotency_key, fingerprint)
        if existing:
            return existing
        now = self.now()
        expires = now + (TTL if self.demo else self.retention * 86400)
        visit = self.schedule(form, expires)
        if not visit:
            fail(422, "time_required", "Выберите конкретное время визита.")
        allowed, windows = interval_available(db, self.mode, service, visit, now, minutes=form.minutes)
        if not allowed or not windows["configured"]:
            fail(409, "occupied", "Окно недоступно. Проверьте график и выберите другое время.")
        name = " ".join(form.name.split())
        if not name:
            fail(422, "invalid_contact", "Укажите имя клиента.")
        phone = self.verify_phone(form.phone, None, None)[0] if form.phone else ""
        if self.demo and (form.phone or form.comment):
            fail(422, "demo_contacts", "Контакты и комментарии доступны в рабочей среде.")
        service_price = form.price_rub
        price = f"{service_price:,} ₽".replace(",", " ") if service_price is not None else service["display_price"]
        bid = secrets.token_hex(8)
        db.execute("""INSERT INTO bookings(id,owner,mode,service_id,service_name,price,requested_at,status,
                       idem,fingerprint,source,created,expires,contact_name,contact_phone,duration)
                       VALUES(?,?,?,?,?,?,?,'confirmed',?,?,'admin',?,?,?,?,?)""",
                   (bid, owner, self.mode, service["id"], service["name"], price, visit,
                    form.idempotency_key, fingerprint, now, expires,
                    "Ручной визит" if self.demo else "", "", form.minutes))
        if not self.demo:
            db.execute("INSERT INTO booking_contacts VALUES(?,?)", (bid, seal(self.contacts_cipher, {
                "name": name, "phone": phone, "comment": form.comment.strip(),
            })))
        return self.find(db, owner, bid)

    def create(self, db, owner, form, source, uid=None, profile=None, trusted_phone=None):
        now = self.now()
        if not self.can_book(uid):
            fail(403, "booking_unavailable", "Запись на посещение пока недоступна.")
        service = SERVICES.get(form.service_id)
        if not service:
            fail(422, "unknown_service", "Выберите услугу из каталога.")
        fingerprint = self.digest("booking", form.model_dump_json())
        existing = self.prior_request(db, owner, form.idempotency_key, fingerprint)
        if existing:
            return existing
        preferences = self.preferences(db, owner) if form.use_profile_preferences else {
            "contact": form.contact_consent, "notifications": form.notification_consent,
        }
        bid = secrets.token_hex(8)
        expires = now + (TTL if self.demo else self.retention * 86400)
        visit = self.schedule(form, expires)
        if visit and not interval_available(db, self.mode, service, visit, now)[0]:
            fail(409, "occupied", "Это окно недоступно. Выберите другое время.")
        binding = db.execute("SELECT * FROM admin WHERE revoked IS NULL").fetchone()
        verified = False
        if self.demo:
            if form.use_saved_contact or form.contact_proof or form.contact_name is not None or form.contact_phone is not None or form.contact_consent:
                fail(422, "demo_contacts", "В демо используются только тестовые контакты.")
            name, phone = "Тестовый клиент", "Демонстрационный контакт — без реального номера"
        else:
            if not uid or not binding or not binding["tested"]:
                fail(503, "live_unconfigured", "Приём заявок временно недоступен.")
            name = " ".join((form.contact_name or (profile or {}).get("display_name", "")).split())[:80]
            if not preferences["contact"] or not name:
                fail(422, "invalid_contact", "Укажите имя и подтвердите согласие на передачу контакта.")
            if form.use_saved_contact:
                if form.contact_phone or form.contact_proof:
                    fail(422, "invalid_contact", "Выберите один способ указать телефон.")
                saved = db.execute("SELECT payload FROM profile_contacts WHERE owner=? AND expires>?",
                                   (owner, now)).fetchone()
                contact = unseal(self.contacts_cipher, saved["payload"]) if saved else None
                if not contact:
                    fail(422, "invalid_contact", "Введите номер телефона.")
                phone, verified = contact["phone"], contact["verified"]
            else:
                phone, verified = self.verify_phone(form.contact_phone, form.contact_proof, uid)
                self.record_phone_proof(db, uid, form.contact_proof)
                verified = verified or bool(source == "bot" and trusted_phone == phone)
            contact = {"name": name, "phone": phone, "uid": uid,
                       "profile_name": (profile or {}).get("display_name", "")}
            db_contact = seal(self.contacts_cipher, contact)
            self.save_contact(db, owner, phone, verified)
            if not form.use_profile_preferences:
                self.set_preferences(db, owner, contact=True, notifications=True if form.notification_consent else None)
            name, phone = "", ""
        self.limit(db, f"booking:{owner}", 8, 86400)
        if self.admin_enabled:
            self.limit(db, f"delivery:{self.mode}", 20, 3600)
        db.execute("""INSERT INTO bookings(id,owner,mode,service_id,service_name,price,requested_at,status,revision,
                    idem,fingerprint,source,created,expires,contact_name,contact_phone,contact_consent_at,
                    consent_version,contact_verified) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                   (bid, owner, self.mode, service["id"], service["name"], service["display_price"], visit,
                    "requested", 1, form.idempotency_key, fingerprint, source, now, expires,
                    name, phone, now if not self.demo else None, 1 if not self.demo else None, verified))
        if not self.demo:
            db.execute("INSERT INTO booking_contacts VALUES(?,?)", (bid, db_contact))
        admin_status = "queued" if self.admin_enabled and binding and binding["tested"] else (
            "unconfigured" if self.admin_enabled else "disabled")
        self.enqueue(db, bid, "new_booking", 0, now, admin_status, binding["id"] if binding else None)
        route = bool(preferences["notifications"] and uid and self.cipher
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

    @staticmethod
    def version(row):
        return row["action_version"] or row["revision"]

    def transition(self, db, row, action, version, visit=None, minutes=None):
        now = self.now()
        if self.version(row) != version:
            fail(409, "stale", "Заявка уже изменилась. Откройте актуальную карточку.")
        allowed = {
            "confirm": ("requested",), "propose": ("requested", "confirmed"),
            "accept": ("proposed",), "request_other": ("proposed",),
            "reject": ("requested", "proposed"), "admin_cancel": ("confirmed",),
            "move": ("requested", "proposed", "confirmed"),
            "cancel": ("requested", "proposed", "confirmed"),
        }
        if row["status"] not in allowed[action] or row["expires"] <= now:
            fail(409, "inactive", "Это действие больше недоступно.")
        old_visit = row["requested_at"]
        if old_visit and old_visit <= now and action not in {"move", "propose", "request_other"}:
            fail(409, "past", "Выбранное время уже прошло.")
        status = {
            "confirm": "confirmed", "accept": "confirmed", "propose": "proposed",
            "request_other": "requested", "move": "requested", "reject": "rejected",
            "cancel": "cancelled", "admin_cancel": "cancelled",
        }[action]
        service = SERVICES.get(row["service_id"])
        if not service:
            fail(409, "service_unavailable", "Услуга больше недоступна для согласования.")
        duration = minutes or row["duration"] or duration_for(db, self.mode, service)
        held_start, held_duration = row["held_start"], row["held_duration"]
        changes_schedule = action in {"move", "propose", "request_other", "accept"} or bool(action == "confirm" and held_start)
        new_visit = None if action == "request_other" else visit if action in {"move", "propose"} else old_visit
        if action in {"confirm", "accept", "propose", "move"} and new_visit:
            allowed, slots = interval_available(
                db, self.mode, service, new_visit, now, minutes=duration, exclude=row["id"])
            if not allowed:
                fail(409, "occupied", "Это окно недоступно или пересекается с визитом.")
            if action != "move" and not self.demo and (
                not duration or not slots["configured"]
                or (not service["specialist_id"] and action != "accept" and not minutes)
            ):
                fail(409, "setup_required", "Укажите длительность и согласуйте назначение в кабинете Елены. Проверьте рабочие часы.")
        if action in {"confirm", "accept", "propose"} and not new_visit:
            fail(409, "time_required", "Сначала согласуйте конкретное будущее время.")
        if new_visit and new_visit >= row["expires"] - 3600:
            fail(422, "invalid_schedule", "Выберите время в пределах срока заявки.")
        if action in {"propose", "move"} and row["status"] == "confirmed":
            held_start, held_duration = old_visit, row["duration"]
        if action == "request_other" and held_start:
            status, new_visit, duration = "confirmed", held_start, held_duration
            held_start = held_duration = None
        if action in {"confirm", "accept", "cancel", "admin_cancel"}:
            held_start = held_duration = None
        if action == "reject" and held_start:
            status, new_visit, duration = "confirmed", held_start, held_duration
            held_start = held_duration = None
            changes_schedule = True
        revision = row["revision"] + int(changes_schedule)
        version += 1
        db.execute("""UPDATE bookings SET status=?,requested_at=?,revision=?,action_version=?,previous_visit=?,
                      duration=?,held_start=?,held_duration=? WHERE id=?""",
                   (status, new_visit, revision, version, old_visit, duration, held_start, held_duration, row["id"]))
        terminal = status in {"cancelled", "rejected"}
        db.execute("""UPDATE outbox SET status='superseded' WHERE booking=? AND status='queued'
                      AND (kind NOT IN ('new_booking','client_received','client_reminder')
                        OR ? OR (kind='client_reminder' AND ?))""",
                   (row["id"], terminal, changes_schedule))
        route = db.execute("SELECT 1 FROM routes WHERE booking=? AND expires>?", (row["id"], now)).fetchone()
        if changes_schedule:
            reminder_visit = held_start or (new_visit if status != "proposed" else None)
            old_reminder = db.execute("""SELECT status,error FROM outbox WHERE booking=?
                                       AND kind='client_reminder' AND revision=?""",
                                      (row["id"], row["revision"])).fetchone()
            if (reminder_visit and reminder_visit == (row["held_start"] or old_visit) and old_reminder
                    and (old_reminder["status"] == "sent" or old_reminder["error"] == "same_visit_already_sent")):
                self.enqueue(db, row["id"], "client_reminder", revision, now, "skipped",
                             error="same_visit_already_sent")
            else:
                self.reminder(db, row["id"], revision, reminder_visit, route)
        binding = db.execute("SELECT id FROM admin WHERE revoked IS NULL AND tested IS NOT NULL").fetchone()
        if binding and self.admin_enabled:
            kind = "admin_client_cancel" if action == "cancel" else ("admin_cancel" if action == "admin_cancel" else "admin_" + action)
            self.enqueue(db, row["id"], kind, version, now, "queued", binding["id"])
        client_kind = {
            "confirm": "client_confirmed", "accept": "client_confirmed", "propose": "client_proposed",
            "request_other": "client_request_other", "move": "client_move", "reject": "client_rejected",
            "cancel": "client_cancelled", "admin_cancel": "client_cancelled",
        }[action]
        if action in {"request_other", "reject"} and status == "confirmed":
            client_kind = "client_original_retained"
        self.enqueue(db, row["id"], client_kind, version, now,
                     "queued" if route and self.client_enabled else "disabled")
        return self.find(db, row["owner"], row["id"])

    def change(self, db, row, form):
        if form.version is None and not self.demo:
            fail(409, "stale", "Обновите заявку перед изменением.")
        version = form.version or self.version(row)
        if form.cancel or form.action:
            return self.transition(db, row, "cancel" if form.cancel else form.action, version)
        visit = self.schedule(form, row["expires"])
        if visit == row["requested_at"] and row["status"] == "requested" and version == self.version(row):
            return row
        return self.transition(db, row, "move", version, visit)

    def revoke_route(self, db, owner):
        clause = "SELECT id FROM bookings WHERE owner=? AND mode=?"
        args = (owner, self.mode)
        db.execute(f"DELETE FROM routes WHERE booking IN ({clause})", args)
        db.execute(f"""UPDATE outbox SET status='superseded' WHERE booking IN ({clause})
                      AND kind LIKE 'client_%' AND status='queued'""", args)

    def confirm(self, db, bid, revision):
        row = db.execute("SELECT * FROM bookings WHERE id=? AND mode=? AND expires>?",
                         (bid, self.mode, self.now())).fetchone()
        if not row or row["revision"] != revision or row["action_version"] is not None:
            return False
        try:
            self.transition(db, row, "confirm", self.version(row))
        except HTTPException:
            return False
        return True

    def public(self, db, row):
        job = db.execute("""SELECT status FROM outbox WHERE booking=? AND kind LIKE 'client_%'
                            AND kind!='client_reminder' ORDER BY id DESC LIMIT 1""",
                         (row["id"],)).fetchone()
        route = db.execute("SELECT 1 FROM routes WHERE booking=?", (row["id"],)).fetchone()
        return {key: row[key] for key in ("id", "status", "service_id", "service_name", "price", "revision")} | {
            "requested_at": datetime.fromtimestamp(row["requested_at"], MOSCOW).isoformat() if row["requested_at"] else None,
            "notifications": job["status"] if route and job else "unavailable",
            "version": self.version(row),
            "duration": row["duration"],
            "held_at": datetime.fromtimestamp(row["held_start"], MOSCOW).isoformat() if row["held_start"] else None,
        }
