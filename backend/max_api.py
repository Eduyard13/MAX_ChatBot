import os
import hashlib
import ssl
import random
from datetime import datetime

import certifi
import httpx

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
