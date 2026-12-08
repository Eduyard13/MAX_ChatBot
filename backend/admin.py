"""Authenticated operations for the existing verified MAX administrator."""
from datetime import date, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from .actions import tested_binding
from .calendar import availability, duration_for, intersects, occupancy
from .migration import unseal
from .store import MOSCOW, SERVICES, Schedule, fail


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Action(Schedule):
    action: Literal["confirm", "propose", "reject", "admin_cancel", "duration"]
    version: int = Field(ge=1)
    minutes: int | None = Field(default=None, ge=15, le=720)


class Manual(Schedule):
    service_id: str = Field(max_length=32)
    idempotency_key: str = Field(min_length=12, max_length=80)
    name: str = Field(min_length=1, max_length=80)
    phone: str = Field(default="", max_length=30)
    price_rub: int | None = Field(default=None, ge=0, le=10_000_000)
    minutes: int = Field(ge=15, le=720)
    comment: str = Field(default="", max_length=500)


class Range(Payload):
    start: int = Field(ge=0, lt=1440)
    end: int = Field(gt=0, le=1440)


class Hours(Range):
    weekday: int = Field(ge=0, le=6)


class Settings(Payload):
    step: int = Field(ge=15, le=120)
    hours: list[Hours] = Field(max_length=42)


class ExceptionRange(Range):
    day: date
    kind: Literal["open", "closed", "busy"]


class Duration(Payload):
    minutes: int | None = Field(ge=15, le=720)


def admin_router(store, who, lock):
    router = APIRouter(prefix="/api/admin")

    def require(db, request):
        _, uid = who(db, request)
        binding = tested_binding(db, uid)
        if not binding or not store.admin_enabled:
            fail(403, "admin_required", "Управление записями доступно администратору.")
        return binding["id"]

    def booking(db, booking_id):
        row = db.execute("SELECT * FROM bookings WHERE id=? AND mode=? AND expires>?",
                         (booking_id, store.mode, store.now())).fetchone()
        if not row:
            fail(404, "not_found", "Заявка не найдена.")
        return row

    def card(db, row):
        saved = db.execute("SELECT payload FROM booking_contacts WHERE booking=?", (row["id"],)).fetchone()
        contact = (unseal(store.contacts_cipher, saved["payload"]) or {}) if saved else {}
        uid = contact.get("uid")
        return store.public(db, row) | {
            "contact_name": contact.get("name") or row["contact_name"],
            "phone": contact.get("phone") or row["contact_phone"],
            "contact_verified": bool(row["contact_verified"]),
            "mention": f"max://user/{uid}" if type(uid) is int and uid > 0 else None,
            "profile_name": contact.get("profile_name"),
            "source": row["source"],
            "comment": contact.get("comment", ""),
        }

    @router.get("/bookings")
    def bookings(request: Request):
        with store.connect() as db:
            require(db, request)
            rows = db.execute("""SELECT * FROM bookings WHERE mode=? AND expires>?
                                 ORDER BY requested_at IS NULL,requested_at,created DESC""",
                              (store.mode, store.now())).fetchall()
            requests = {}
            for row in rows:
                when = row["requested_at"]
                service = SERVICES.get(row["service_id"])
                if row["status"] in {"requested", "proposed"} and when and service and when > store.now():
                    minutes = row["duration"] or duration_for(db, store.mode, service) or 1
                    requests[row["id"]] = (when, when + minutes * 60)
            return [card(db, row) | {"competing": row["id"] in requests and any(
                other != row["id"] and intersects(requests[row["id"]], interval)
                for other, interval in requests.items()
            )} for row in rows]


    @router.post("/bookings")
    async def manual(form: Manual, request: Request):
        async with lock:
            with store.connect(True) as db:
                admin = require(db, request)
                return card(db, store.create_manual(db, admin, form))

    @router.get("/availability")
    def manual_slots(service_id: str, day: date, minutes: int, request: Request):
        with store.connect() as db:
            require(db, request)
            service = SERVICES.get(service_id)
            today = datetime.fromtimestamp(store.now(), MOSCOW).date()
            if not service or not 15 <= minutes <= 720 or not today <= day <= today + timedelta(days=6 if store.demo else store.horizon):
                fail(422, "invalid_range", "Укажите услугу, дату и длительность.")
            result = availability(db, store.mode, service, day, store.now(), minutes=minutes)
            if not result["configured"]:
                result["times"] = []
            return result

    @router.get("/bookings/{booking_id}")
    def detail(booking_id: str, request: Request):
        with store.connect() as db:
            require(db, request)
            return card(db, booking(db, booking_id))

    @router.get("/bookings/{booking_id}/availability")
    def slots(booking_id: str, day: date, request: Request, minutes: int | None = None):
        with store.connect() as db:
            require(db, request)
            row = booking(db, booking_id)
            today = datetime.fromtimestamp(store.now(), MOSCOW).date()
            if day < today or day > today + timedelta(days=store.horizon) or minutes is not None and not 15 <= minutes <= 720:
                fail(422, "invalid_range", "Укажите дату в пределах периода записи и допустимую длительность.")
            service = SERVICES.get(row["service_id"])
            if not service:
                fail(409, "service_unavailable", "Услуга больше недоступна.")
            return availability(db, store.mode, service, day, store.now(), minutes=minutes or row["duration"],
                                exclude=booking_id)

    @router.post("/bookings/{booking_id}")
    async def action(booking_id: str, form: Action, request: Request):
        async with lock:
            with store.connect(True) as db:
                require(db, request)
                row = booking(db, booking_id)
                if form.action == "duration":
                    if store.version(row) != form.version or row["status"] != "confirmed" or not form.minutes:
                        fail(409, "inactive", "Обновите карточку подтверждённого визита.")
                    visit = row["requested_at"]
                    if not visit:
                        fail(409, "inactive", "У визита нет назначенного времени.")
                    day = datetime.fromtimestamp(visit, MOSCOW).date()
                    if any(intersects((visit, visit + form.minutes * 60), block) for block in occupancy(
                            db, store.mode, day, store.now(), exclude=row["id"], include_unknown=False)):
                        fail(409, "occupied", "Длительность пересекается с другим визитом.")
                    version = store.version(row) + 1
                    db.execute("UPDATE bookings SET duration=?,action_version=? WHERE id=?",
                               (form.minutes, version, row["id"]))
                    binding = db.execute("SELECT id FROM admin WHERE revoked IS NULL AND tested IS NOT NULL").fetchone()
                    store.enqueue(db, row["id"], "admin_duration", version, store.now(), "queued", binding["id"])
                    return card(db, booking(db, booking_id))
                visit = store.schedule(form, row["expires"]) if form.action == "propose" else None
                return card(db, store.transition(db, row, form.action, form.version, visit, form.minutes))

    @router.get("/calendar")
    def calendar(request: Request):
        with store.connect() as db:
            require(db, request)
            setting = db.execute("SELECT step FROM calendar_settings WHERE mode=?", (store.mode,)).fetchone()
            return {
                "step": setting[0] if setting else 120,
                "configured": setting is not None,
                "hours": [dict(row) for row in db.execute(
                    "SELECT weekday,start,end FROM calendar_hours WHERE mode=? ORDER BY weekday,start", (store.mode,))],
                "exceptions": [dict(row) for row in db.execute(
                    "SELECT id,day,kind,start,end FROM calendar_exceptions WHERE mode=? AND day>=? ORDER BY day,start",
                    (store.mode, datetime.fromtimestamp(store.now(), MOSCOW).date().isoformat()))],
                "durations": dict(db.execute("SELECT service,minutes FROM calendar_durations WHERE mode=?", (store.mode,))),
            }

    @router.post("/calendar")
    async def settings(form: Settings, request: Request):
        async with lock:
            with store.connect(True) as db:
                require(db, request)
                previous = {}
                for interval in sorted(form.hours, key=lambda x: (x.weekday, x.start)):
                    if interval.start >= interval.end or previous.get(interval.weekday, 0) > interval.start:
                        fail(422, "invalid_range", "Проверьте границы и пересечения рабочих интервалов.")
                    previous[interval.weekday] = interval.end
                db.execute("INSERT OR REPLACE INTO calendar_settings VALUES(?,?)", (store.mode, form.step))
                db.execute("DELETE FROM calendar_hours WHERE mode=?", (store.mode,))
                db.executemany("INSERT INTO calendar_hours VALUES(?,?,?,?)",
                               [(store.mode, x.weekday, x.start, x.end) for x in form.hours])
        return {"ok": True}

    @router.post("/calendar/exception")
    async def exception(form: ExceptionRange, request: Request):
        async with lock:
            with store.connect(True) as db:
                require(db, request)
                today = datetime.fromtimestamp(store.now(), MOSCOW).date()
                if not today <= form.day <= today + timedelta(days=365) or form.start >= form.end:
                    fail(422, "invalid_range", "Проверьте дату и интервал.")
                db.execute("""INSERT OR IGNORE INTO calendar_exceptions(mode,day,kind,start,end)
                              VALUES(?,?,?,?,?)""",
                           (store.mode, form.day.isoformat(), form.kind, form.start, form.end))
        return {"ok": True}

    @router.delete("/calendar/exception/{item}")
    async def delete_exception(item: int, request: Request):
        async with lock:
            with store.connect(True) as db:
                require(db, request)
                db.execute("DELETE FROM calendar_exceptions WHERE id=? AND mode=?", (item, store.mode))
        return {"ok": True}

    @router.post("/calendar/duration/{service_id}")
    async def service_duration(service_id: str, form: Duration, request: Request):
        async with lock:
            with store.connect(True) as db:
                require(db, request)
                if service_id not in SERVICES:
                    fail(404, "not_found", "Услуга не найдена.")
                if form.minutes is None:
                    db.execute("DELETE FROM calendar_durations WHERE mode=? AND service=?", (store.mode, service_id))
                else:
                    db.execute("INSERT OR REPLACE INTO calendar_durations VALUES(?,?,?)",
                               (store.mode, service_id, form.minutes))
        return {"ok": True}

    return router
