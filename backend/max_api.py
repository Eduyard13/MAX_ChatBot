import os
from html import escape
import hashlib
import ssl
import random
from datetime import datetime

import certifi
import httpx

from .actions import admin_buttons, client_buttons
from .migration import unseal
from .store import MOSCOW, STUDIO

BASE = "https://platform-api2.max.ru"
UPDATES = ["bot_started", "bot_stopped", "dialog_removed", "message_created", "message_callback"]


# Russian Trusted Root CA, required by the official MAX API since July 2026.
# Published fingerprint cross-checked before inclusion. Trust is scoped to MaxAPI.
MAX_ROOT_CA = """-----BEGIN CERTIFICATE-----
MIIFwjCCA6qgAwIBAgICEAAwDQYJKoZIhvcNAQELBQAwcDELMAkGA1UEBhMCUlUx
PzA9BgNVBAoMNlRoZSBNaW5pc3RyeSBvZiBEaWdpdGFsIERldmVsb3BtZW50IGFu
ZCBDb21tdW5pY2F0aW9uczEgMB4GA1UEAwwXUnVzc2lhbiBUcnVzdGVkIFJvb3Qg
Q0EwHhcNMjIwMzAxMjEwNDE1WhcNMzIwMjI3MjEwNDE1WjBwMQswCQYDVQQGEwJS
VTE/MD0GA1UECgw2VGhlIE1pbmlzdHJ5IG9mIERpZ2l0YWwgRGV2ZWxvcG1lbnQg
YW5kIENvbW11bmljYXRpb25zMSAwHgYDVQQDDBdSdXNzaWFuIFRydXN0ZWQgUm9v
dCBDQTCCAiIwDQYJKoZIhvcNAQEBBQADggIPADCCAgoCggIBAMfFOZ8pUAL3+r2n
qqE0Zp52selXsKGFYoG0GM5bwz1bSFtCt+AZQMhkWQheI3poZAToYJu69pHLKS6Q
XBiwBC1cvzYmUYKMYZC7jE5YhEU2bSL0mX7NaMxMDmH2/NwuOVRj8OImVa5s1F4U
zn4Kv3PFlDBjjSjXKVY9kmjUBsXQrIHeaqmUIsPIlNWUnimXS0I0abExqkbdrXbX
YwCOXhOO2pDUx3ckmJlCMUGacUTnylyQW2VsJIyIGA8V0xzdaeUXg0VZ6ZmNUr5Y
Ber/EAOLPb8NYpsAhJe2mXjMB/J9HNsoFMBFJ0lLOT/+dQvjbdRZoOT8eqJpWnVD
U+QL/qEZnz57N88OWM3rabJkRNdU/Z7x5SFIM9FrqtN8xewsiBWBI0K6XFuOBOTD
4V08o4TzJ8+Ccq5XlCUW2L48pZNCYuBDfBh7FxkB7qDgGDiaftEkZZfApRg2E+M9
G8wkNKTPLDc4wH0FDTijhgxR3Y4PiS1HL2Zhw7bD3CbslmEGgfnnZojNkJtcLeBH
BLa52/dSwNU4WWLubaYSiAmA9IUMX1/RpfpxOxd4Ykmhz97oFbUaDJFipIggx5sX
ePAlkTdWnv+RWBxlJwMQ25oEHmRguNYf4Zr/Rxr9cS93Y+mdXIZaBEE0KS2iLRqa
OiWBki9IMQU4phqPOBAaG7A+eP8PAgMBAAGjZjBkMB0GA1UdDgQWBBTh0YHlzlpf
BKrS6badZrHF+qwshzAfBgNVHSMEGDAWgBTh0YHlzlpfBKrS6badZrHF+qwshzAS
BgNVHRMBAf8ECDAGAQH/AgEEMA4GA1UdDwEB/wQEAwIBhjANBgkqhkiG9w0BAQsF
AAOCAgEAALIY1wkilt/urfEVM5vKzr6utOeDWCUczmWX/RX4ljpRdgF+5fAIS4vH
tmXkqpSCOVeWUrJV9QvZn6L227ZwuE15cWi8DCDal3Ue90WgAJJZMfTshN4OI8cq
W9E4EG9wglbEtMnObHlms8F3CHmrw3k6KmUkWGoa+/ENmcVl68u/cMRl1JbW2bM+
/3A+SAg2c6iPDlehczKx2oa95QW0SkPPWGuNA/CE8CpyANIhu9XFrj3RQ3EqeRcS
AQQod1RNuHpfETLU/A2gMmvn/w/sx7TB3W5BPs6rprOA37tutPq9u6FTZOcG1Oqj
C/B7yTqgI7rbyvox7DEXoX7rIiEqyNNUguTk/u3SZ4VXE2kmxdmSh3TQvybfbnXV
4JbCZVaqiZraqc7oZMnRoWrXRG3ztbnbes/9qhRGI7PqXqeKJBztxRTEVj8ONs1d
WN5szTwaPIvhkhO3CO5ErU2rVdUr89wKpNXbBODFKRtgxUT70YpmJ46VVaqdAhOZ
D9EUUn4YaeLaS8AjSF/h7UkjOibNc4qVDiPP+rkehFWM66PVnP1Msh93tc+taIfC
EYVMxjh8zNbFuoc7fzvvrFILLe7ifvEIUqSVIC/AzplM/Jxw7buXFeGP1qVCBEHq
391d/9RAfaZ12zkwFsl+IKwE/OZxW8AHa9i1p4GO0YSNuczzEm4=
-----END CERTIFICATE-----
"""
MAX_ROOT_SHA256 = "d26d2d0231b7c39f92cc738512ba54103519e4405d68b5bd703e9788ca8ecf31"


def max_tls_context():
    if hashlib.sha256(ssl.PEM_cert_to_DER_cert(MAX_ROOT_CA)).hexdigest() != MAX_ROOT_SHA256:
        raise RuntimeError("MAX root CA fingerprint mismatch")
    context = ssl.create_default_context(cafile=os.getenv("SSL_CERT_FILE") or certifi.where())
    context.load_verify_locations(cadata=MAX_ROOT_CA)
    return context


def app_button(label, route):
    return {"type": "open_app", "text": label, "web_app": STUDIO["bot_username"], "payload": route}


class MaxAPI:
    def __init__(self, token):
        self.client = httpx.AsyncClient(
            base_url=BASE, headers={"Authorization": token}, timeout=8,
            verify=max_tls_context(),
        )

    async def send(self, uid, text, buttons=None, *, format=None):
        data = {"text": text, "notify": True}
        if format:
            data["format"] = format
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

    async def edit_card(self, message_id, text, buttons, markup):
        attachments = [{"type": "inline_keyboard", "payload": {"buttons": buttons}}] if buttons else []
        data = {"text": text, "attachments": attachments, "format": markup, "notify": False}
        try:
            response = await self.client.put("/messages", params={"message_id": message_id}, json=data)
        except httpx.TransportError:
            # Reapplying the same complete card is safe after an ambiguous edit.
            return "retry", "edit_transport", None
        if response.status_code == 429:
            after = response.headers.get("Retry-After", "")
            return "retry", "429", min(3600, int(after)) if after.isdecimal() and len(after) < 8 else None
        if response.status_code >= 500:
            return "retry", str(response.status_code), None
        if response.is_success:
            try:
                if response.json().get("success") is True:
                    return "sent", None, message_id
            except (ValueError, AttributeError):
                return "retry", "edit_response", None
        return "fallback", None, None

    async def ack(self, callback_id, text=None, buttons=None):
        data = {}
        if text:
            attachments = [{"type": "inline_keyboard", "payload": {"buttons": buttons}}] if buttons else []
            data["message"] = {"text": text, "attachments": attachments}
        try:
            response = await self.client.post("/answers", params={"callback_id": callback_id}, json=data)
            return response.is_success and response.json().get("success") is True
        except (httpx.HTTPError, ValueError, AttributeError):
            return False


def visit_text(row):
    if row["requested_at"] is None:
        return "Время подберём вместе"
    return datetime.fromtimestamp(row["requested_at"], MOSCOW).strftime("%d.%m.%Y в %H:%M (Москва)")


STATUS = {"requested": "Ожидает подтверждения", "proposed": "Предложено другое время",
          "confirmed": "Подтверждена", "rejected": "Отклонена", "cancelled": "Отменена"}
CLIENT_TEXT = {
    "client_received": "Спасибо за выбор ELENIUM! 🤍 Заявка принята. Елена подтвердит время визита.",
    "client_confirmed": "Время визита подтверждено! 🤍",
    "client_proposed": "Елена предлагает другое время. Подойдёт ли вам?",
    "client_original_retained": "Перенос не состоялся. Ваша первоначальная запись подтверждена и остаётся в силе.",
    "client_request_other": "Получили ваш ответ. Новое время можно указать в профиле.",
    "client_move": "Получили ваше пожелание перенести визит. Ожидайте подтверждения.",
    "client_rejected": "К сожалению, согласовать это время не получилось. Будем рады подобрать другой вариант.",
    "client_cancelled": "Ваша запись отменена. Будем рады помочь, если захотите выбрать другое время.",
}


def is_admin(kind):
    return kind == "new_booking" or kind.startswith("admin_")


def render(store, row, job, contact):
    kind = job["kind"]
    demo = row["mode"] == "demo"
    held = row["held_start"]
    visit = visit_text({"requested_at": held}) if kind == "client_reminder" and held else visit_text(row)
    if is_admin(kind):
        title = "ТЕСТОВАЯ ЗАЯВКА" if demo else "Новая заявка" if kind == "new_booking" else "Изменение заявки"
        source = {"bot": "Чат-бот MAX", "admin": "Ручная запись"}.get(row["source"], "Мини-приложение")
        name = escape(contact.get("name") or row["contact_name"] or "—")
        profile = contact.get("profile_name")
        uid = contact.get("uid")
        if profile and type(uid) is int and uid > 0:
            label = escape(profile)
            mention = f'<a href="max://user/{uid}">{label}</a>'
            name = mention if name == label else f"{name} · {mention}"
        phone = escape(contact.get("phone") or row["contact_phone"] or "Контакт не предоставлен")
        message = (f"{title} · ELENIUM\n№ {row['id']}\nКлиент: {name}"
                   f"\nУслуга: {escape(row['service_name'])}\nСтоимость: {escape(row['price'])}"
                   f"\nДата и время: {visit}\nКонтакт: {phone}\nИсточник: {source}\nСтатус: {STATUS[row['status']]}")
        if row["duration"]:
            message += f"\nДлительность: {row['duration']} мин"
        if kind != "new_booking" and row["previous_visit"] and row["previous_visit"] != row["requested_at"]:
            message += "\nРанее: " + visit_text({"requested_at": row["previous_visit"]})
        if held:
            message += "\nИсходный визит сохранён: " + visit_text({"requested_at": held})
        if not demo and (contact.get("phone") or row["contact_phone"]):
            message += "\nТелефон подтверждён MAX." if row["contact_verified"] else "\nНомер указан клиентом."
        return message, admin_buttons(store, row, job["binding"]), "html"
    prefix = "ДЕМО · ELENIUM\n" if demo else "ELENIUM\n"
    reservation = f"{row['service_name']} · {visit}"
    if kind == "client_reminder":
        content = ("Добрый день! 🤍 Напоминаем о согласованном визите." if row["status"] == "confirmed" or held
                   else "Напоминаем о вашей заявке 🤍 Время пока ожидает согласования.")
    elif row["status"] == "confirmed" and kind in {"client_request_other", "client_rejected"}:
        content = CLIENT_TEXT["client_original_retained"]
    else:
        content = CLIENT_TEXT[kind]
    if not demo and contact.get("name"):
        content = f"{contact['name']}, {content[0].lower() + content[1:]}"
    address = f"\n{STUDIO['contacts']['address']}" if not demo and row["status"] == "confirmed" else ""
    if held and kind == "client_proposed":
        reservation += "\nИсходный визит сохранён: " + visit_text({"requested_at": held})
    buttons = client_buttons(store, row) if kind == "client_proposed" else []
    buttons.append([app_button("Новая заявка", "booking") if kind == "client_rejected"
                    else app_button("Мои записи", "profile")])
    return f"{prefix}{content}\n{reservation}{address}", buttons, None


def recipient(store, db, job, row):
    now = store.now()
    kind = job["kind"]
    if row["mode"] != store.mode or row["expires"] <= now or (not store.demo and not store.production):
        return None
    terminal = row["status"] in {"cancelled", "rejected"}
    if terminal and kind not in {"client_cancelled", "client_rejected", "admin_cancel", "admin_client_cancel", "admin_reject"}:
        return None
    expected = row["revision"] if kind == "client_reminder" else store.version(row)
    if kind not in {"new_booking", "client_received"} and job["revision"] != expected:
        # Legacy queued confirmations used the schedule revision.
        if not (kind == "client_confirmed" and row["action_version"] is None and job["revision"] == row["revision"]):
            return None
    if is_admin(kind):
        binding = db.execute("SELECT * FROM admin WHERE id=? AND tested IS NOT NULL AND revoked IS NULL",
                             (job["binding"],)).fetchone()
        if not (store.admin_enabled and binding):
            return None
        admin = binding["recipient"]
        return admin if store.can_book(int(admin)) else None
    deadline = row["held_start"] if kind == "client_reminder" and row["held_start"] else row["requested_at"]
    if not store.cipher or (not terminal and deadline and deadline <= now):
        return None
    if kind == "client_confirmed" and row["status"] != "confirmed":
        return None
    enabled = store.reminders if job["kind"] == "client_reminder" else store.client_enabled
    route = db.execute("SELECT * FROM routes WHERE booking=? AND expires>?", (row["id"], now)).fetchone()
    if enabled and route:
        from cryptography.fernet import InvalidToken
        try:
            uid = store.cipher.decrypt(route["recipient"].encode()).decode()
            return uid if store.can_book(int(uid)) else None
        except InvalidToken:
            return None
    return None


async def dispatch(store, api):
    now = store.now()
    with store.connect(write=True) as db:
        store.clean(db)
        db.execute("""UPDATE outbox SET status='delivery_unknown',error='expired_lease'
                      WHERE status='sending' AND lease<=?""", (now,))
        if not api or (not store.demo and not store.production):
            return
        job = db.execute("""SELECT o.* FROM outbox o JOIN bookings b ON b.id=o.booking
                            WHERE b.mode=? AND o.status='queued' AND o.due<=? ORDER BY o.due,o.id LIMIT 1""",
                         (store.mode, now)).fetchone()
        if not job:
            return
        row = db.execute("SELECT * FROM bookings WHERE id=?", (job["booking"],)).fetchone()
        uid = recipient(store, db, job, row)
        if not uid:
            db.execute("UPDATE outbox SET status='skipped',error='stale_or_unavailable' WHERE id=?", (job["id"],))
            return
        if job["kind"] == "client_reminder":
            receipt = db.execute("""SELECT status,sent_at FROM outbox WHERE booking=?
                                  AND kind IN ('client_received','client_confirmed') AND status IN ('queued','sending','sent')
                                  ORDER BY CASE WHEN status IN ('queued','sending') THEN 0 ELSE 1 END,sent_at DESC LIMIT 1""",
                                 (row["id"],)).fetchone()
            if receipt and (receipt["status"] in {"queued", "sending"} or (receipt["sent_at"] or 0) > now - 60):
                db.execute("UPDATE outbox SET due=? WHERE id=?", (now + 60, job["id"]))
                return
        db.execute("UPDATE outbox SET status='sending',lease=?,attempts=attempts+1 WHERE id=?",
                   (now + 30, job["id"]))
        saved = db.execute("SELECT payload FROM booking_contacts WHERE booking=?", (row["id"],)).fetchone()
        contact = unseal(store.contacts_cipher, saved["payload"]) if saved else None
        message, buttons, markup = render(store, row, job, contact or {})
        card = None
        if job["kind"] in {"admin_confirm", "admin_propose", "admin_reject", "admin_cancel", "admin_duration"}:
            card = db.execute("""SELECT message_id FROM outbox WHERE booking=? AND binding=?
                                AND status='sent' AND message_id IS NOT NULL AND id<?
                                ORDER BY id DESC LIMIT 1""",
                              (row["id"], job["binding"], job["id"])).fetchone()
    status, error, result = ("fallback", None, None)
    if card:
        status, error, result = await api.edit_card(card["message_id"], message, buttons, markup)
    if status == "fallback":
        status, error, result = await api.send(uid, message, buttons, format=markup)
    due = now
    if status == "retry":
        status = "queued" if job["attempts"] < 4 else "failed"
        due = store.now() + max(result or 0, 15 * 2 ** job["attempts"] + random.randrange(8))
    with store.connect(write=True) as db:
        db.execute("""UPDATE outbox SET status=?,error=?,due=?,lease=NULL,message_id=?,sent_at=?
                      WHERE id=? AND status='sending'""",
                   (status, error, due, result if status == "sent" else None,
                    store.now() if status == "sent" else None, job["id"]))
        if error in {"403", "404"} and not is_admin(job["kind"]):
            store.revoke_route(db, row["owner"])
