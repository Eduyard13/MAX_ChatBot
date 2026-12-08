import os
import random
from datetime import datetime

import httpx

from .store import MOSCOW, STUDIO

BASE = "https://platform-api2.max.ru"
UPDATES = ["bot_started", "bot_stopped", "dialog_removed", "message_created", "message_callback"]


def app_button(label, route):
    return {"type": "open_app", "text": label, "web_app": STUDIO["bot_username"], "payload": route}


class MaxAPI:
    def __init__(self, token):
        self.client = httpx.AsyncClient(
            base_url=BASE, headers={"Authorization": token}, timeout=8,
            verify=os.getenv("SSL_CERT_FILE") or True,
        )

    async def send(self, uid, text, buttons=None):
        data = {"text": text, "notify": True}
        if buttons:
            data["attachments"] = [{"type": "inline_keyboard", "payload": {"buttons": buttons}}]
        try:
            response = await self.client.post("/messages", params={"user_id": uid}, json=data)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            return "retry", "connect", None
        except httpx.TransportError:
            return "delivery_unknown", "transport", None
        if response.status_code == 429:
            after = response.headers.get("Retry-After", "")
            return "retry", "429", min(3600, int(after)) if after.isdecimal() and len(after) < 8 else None
        if response.status_code >= 500:
            return "delivery_unknown", str(response.status_code), None
        if not response.is_success:
            return "failed", str(response.status_code), None
        try:
            mid = response.json()["message"]["body"]["mid"]
            if not isinstance(mid, str) or not mid:
                raise ValueError
        except (ValueError, KeyError, TypeError):
            return "delivery_unknown", "missing_message_id", None
        return "sent", None, mid

    async def ack(self, callback_id):
        try:
            await self.client.post("/answers", params={"callback_id": callback_id}, json={})
        except httpx.HTTPError:
            pass


def visit_text(row):
    if row["requested_at"] is None:
        return "Время подберём вместе"
    return datetime.fromtimestamp(row["requested_at"], MOSCOW).strftime("%d.%m.%Y в %H:%M (Москва)")


def render(row, kind):
    demo = row["mode"] == "demo"
    visit = visit_text(row)
    if kind == "new_booking":
        title = "ТЕСТОВАЯ ЗАЯВКА" if demo else "Новая заявка"
        source = "Чат-бот MAX" if row["source"] == "bot" else "Мини-приложение"
        message = (f"{title} · ELENIUM\n№ {row['id']}\nКлиент: {row['contact_name']}"
                   f"\nУслуга: {row['service_name']}\nСтоимость: {row['price']}\nЖелаемые дата и время: {visit}"
                   f"\nКонтакт: {row['contact_phone']}\nИсточник: {source}\nСтатус: Ожидает согласования")
        if not demo:
            message += "\nТелефон подтверждён MAX." if row["contact_verified"] else "\nТелефон указан клиентом."
        if row["requested_at"]:
            message += f"\nПосле согласования: /admin_confirm {row['id']} {row['revision']}"
        return message, None
    prefix = "ДЕМО · ELENIUM\n" if demo else "ELENIUM\n"
    reservation = f"{row['service_name']} · {visit}"
    if kind == "client_received":
        content = "Спасибо за выбор ELENIUM! 🤍 Заявка принята. Время ещё предстоит согласовать."
    elif kind == "client_confirmed":
        content = "Время визита подтверждено! 🤍"
    elif row["status"] == "confirmed":
        content = "Добрый день! 🤍 Напоминаем о согласованном визите."
    else:
        content = "Напоминаем о вашей заявке 🤍 Время пока ожидает согласования."
    address = f"\n{STUDIO['contacts']['address']}" if not demo and row["status"] == "confirmed" else ""
    return f"{prefix}{content}\n{reservation}{address}\n№ {row['id']}", [[app_button("Мои записи", "profile")]]


def recipient(store, db, job, row):
    now = store.now()
    if row["mode"] != store.mode or row["expires"] <= now or row["status"] == "cancelled":
        return None
    if job["kind"] == "new_booking":
        binding = db.execute("SELECT * FROM admin WHERE id=? AND tested IS NOT NULL AND revoked IS NULL",
                             (job["binding"],)).fetchone()
        return binding["recipient"] if store.admin_enabled and binding else None
    if not store.cipher or (row["requested_at"] and row["requested_at"] <= now):
        return None
    if job["kind"] != "client_received" and job["revision"] != row["revision"]:
        return None
    if job["kind"] == "client_confirmed" and row["status"] != "confirmed":
        return None
    enabled = store.reminders if job["kind"] == "client_reminder" else store.client_enabled
    route = db.execute("SELECT * FROM routes WHERE booking=? AND expires>?", (row["id"], now)).fetchone()
    if enabled and route:
        from cryptography.fernet import InvalidToken
        try:
            return store.cipher.decrypt(route["recipient"].encode()).decode()
        except InvalidToken:
            return None
    return None


async def dispatch(store, api):
    now = store.now()
    with store.connect(write=True) as db:
        store.clean(db)
        db.execute("""UPDATE outbox SET status='delivery_unknown',error='expired_lease'
                      WHERE status='sending' AND lease<=?""", (now,))
        if not api:
            return
        job = db.execute("SELECT * FROM outbox WHERE status='queued' AND due<=? ORDER BY due,id LIMIT 1",
                         (now,)).fetchone()
        if not job:
            return
        row = db.execute("SELECT * FROM bookings WHERE id=?", (job["booking"],)).fetchone()
        uid = recipient(store, db, job, row)
        if not uid:
            db.execute("UPDATE outbox SET status='skipped',error='stale_or_unavailable' WHERE id=?", (job["id"],))
            return
        if job["kind"] == "client_reminder":
            receipt = db.execute("SELECT status,sent_at FROM outbox WHERE booking=? AND kind='client_received'",
                                 (row["id"],)).fetchone()
            if receipt and (receipt["status"] in {"queued", "sending"} or (receipt["sent_at"] or 0) > now - 60):
                db.execute("UPDATE outbox SET due=? WHERE id=?", (now + 60, job["id"]))
                return
        db.execute("UPDATE outbox SET status='sending',lease=?,attempts=attempts+1 WHERE id=?",
                   (now + 30, job["id"]))
    status, error, result = await api.send(uid, *render(row, job["kind"]))
    due = now
    if status == "retry":
        status = "queued" if job["attempts"] < 4 else "failed"
        due = store.now() + max(result or 0, 15 * 2 ** job["attempts"] + random.randrange(8))
    with store.connect(write=True) as db:
        db.execute("""UPDATE outbox SET status=?,error=?,due=?,lease=NULL,message_id=?,sent_at=?
                      WHERE id=? AND status='sending'""",
                   (status, error, due, result if status == "sent" else None,
                    store.now() if status == "sent" else None, job["id"]))
        if error in {"403", "404"} and job["kind"] != "new_booking":
            store.revoke_route(db, row["owner"])
