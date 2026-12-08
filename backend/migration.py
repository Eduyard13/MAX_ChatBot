"""Additive V1.5 schema. Existing booking, session, routing and binding rows keep their keys."""
import json

from cryptography.fernet import InvalidToken

SCHEMA_V3 = (
    """CREATE TABLE IF NOT EXISTS verified_sessions (
        token TEXT PRIMARY KEY REFERENCES sessions(token) ON DELETE CASCADE,
        profile TEXT NOT NULL, launch TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS booking_contacts (
        booking TEXT PRIMARY KEY REFERENCES bookings(id) ON DELETE CASCADE,
        payload TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS profile_contacts (
        owner TEXT PRIMARY KEY, payload TEXT NOT NULL, expires INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS admin_drafts (
        binding INTEGER PRIMARY KEY REFERENCES admin(id),
        booking TEXT NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
        revision INTEGER NOT NULL, action TEXT NOT NULL, visit INTEGER, expires INTEGER NOT NULL, nonce TEXT NOT NULL)""",
)


SCHEMA_V4 = (
    """CREATE TABLE IF NOT EXISTS calendar_settings (
        mode TEXT PRIMARY KEY, step INTEGER NOT NULL CHECK(step BETWEEN 15 AND 120))""",
    """CREATE TABLE IF NOT EXISTS calendar_hours (
        mode TEXT NOT NULL, weekday INTEGER NOT NULL, start INTEGER NOT NULL, end INTEGER NOT NULL,
        PRIMARY KEY(mode,weekday,start), CHECK(weekday BETWEEN 0 AND 6),
        CHECK(start>=0 AND end<=1440 AND start<end))""",
    """CREATE TABLE IF NOT EXISTS calendar_exceptions (
        id INTEGER PRIMARY KEY, mode TEXT NOT NULL, day TEXT NOT NULL, kind TEXT NOT NULL,
        start INTEGER NOT NULL, end INTEGER NOT NULL, CHECK(kind IN ('open','closed','busy')),
        CHECK(start>=0 AND end<=1440 AND start<end), UNIQUE(mode,day,kind,start,end))""",
    """CREATE TABLE IF NOT EXISTS calendar_durations (
        mode TEXT NOT NULL, service TEXT NOT NULL, minutes INTEGER NOT NULL CHECK(minutes BETWEEN 15 AND 720),
        PRIMARY KEY(mode,service))""",
    """CREATE TABLE IF NOT EXISTS contact_exchanges (
        owner TEXT PRIMARY KEY, expires INTEGER NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS booking_calendar ON bookings(mode,status,requested_at)",
)


SCHEMA_V5 = """CREATE TABLE IF NOT EXISTS profile_permissions (
    owner TEXT PRIMARY KEY, contact_at INTEGER, notifications_at INTEGER)"""


def migrate(db):
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version > 5:
        raise RuntimeError("SQLite schema is newer than this application")
    if version == 5:
        return
    columns = {row["name"] for row in db.execute("PRAGMA table_info(bookings)")}
    for name in ("contact_verified", "action_version", "previous_visit", "duration", "held_start", "held_duration"):
        if name not in columns:
            definition = "INTEGER" if name != "contact_verified" else "INTEGER NOT NULL DEFAULT 0"
            db.execute(f"ALTER TABLE bookings ADD COLUMN {name} {definition}")
    for statement in (*SCHEMA_V3, *SCHEMA_V4):
        db.execute(statement)
    db.execute(SCHEMA_V5)
    # Copy only consent that the previous version actually recorded. Revoked routes are absent.
    db.execute("""INSERT OR IGNORE INTO profile_permissions(owner,contact_at,notifications_at)
                  SELECT b.owner,MAX(b.contact_consent_at),MAX(r.consent_at)
                  FROM bookings b LEFT JOIN routes r ON r.booking=b.id
                  WHERE b.mode='live' GROUP BY b.owner
                  HAVING MAX(b.contact_consent_at) IS NOT NULL OR MAX(r.consent_at) IS NOT NULL""")
    db.execute("PRAGMA user_version=5")


def seal(cipher, value):
    return cipher.encrypt(json.dumps(value, ensure_ascii=False).encode()).decode()


def unseal(cipher, value):
    if not cipher or not value:
        return None
    try:
        return json.loads(cipher.decrypt(value.encode()))
    except (InvalidToken, ValueError):
        return None


def migrate_contacts(db, cipher):
    """Encrypt retained V1.4 live contact snapshots once a contact key is configured."""
    if not cipher:
        return
    rows = db.execute("""SELECT id,contact_name,contact_phone FROM bookings
                         WHERE mode='live' AND (contact_name!='' OR contact_phone!='')""").fetchall()
    for row in rows:
        db.execute("INSERT OR IGNORE INTO booking_contacts VALUES(?,?)",
                   (row["id"], seal(cipher, {"name": row["contact_name"], "phone": row["contact_phone"]})))
        db.execute("UPDATE bookings SET contact_name='',contact_phone='' WHERE id=?", (row["id"],))
