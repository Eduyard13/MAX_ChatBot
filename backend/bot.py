import hashlib
import hmac
import json
import os
import re
import secrets
from datetime import date, datetime, timedelta

from fastapi import HTTPException
from pydantic import ValidationError

from .actions import handle_action, tested_binding
from .calendar import availability
from .migration import seal, unseal
from .max_api import app_button, visit_text
from .store import Booking, CATEGORIES, MOSCOW, SERVICES, SLOTS, TTL

WELCOME = "Добро пожаловать в ELENIUM! Здесь можно познакомиться с услугами студии и выбрать удобное время для визита."


def identity(update):
    kind = update.get("update_type")
    message = update.get("message") or {}
    body = message.get("body") or {}
    callback = update.get("callback") or {}
    if kind in {"message_created", "message_callback"}:
        if (message.get("recipient") or {}).get("chat_type") != "dialog":
            return None
        user = callback.get("user") if kind == "message_callback" else message.get("sender")
    elif kind in {"bot_started", "bot_stopped", "dialog_removed"}:
        user = update.get("user")
    else:
        return None
    uid = (user or {}).get("user_id")
    if type(uid) is not int or uid <= 0 or user.get("is_bot") is not False:
        return None
    event_id = callback.get("callback_id") or body.get("mid") or update.get("timestamp")
    return uid, str(event_id), body.get("text") or "", callback, user


def keyboard(nonce, choices):
    return [[{"type": "callback", "text": label, "payload": f"{nonce}:{key}"}] for key, label in choices]


def native_phone(store, update, uid):
    message = update.get("message") or {}
    if update.get("update_type") != "message_created" or message.get("link"):
        return None
    attachments = (message.get("body") or {}).get("attachments") or []
    contacts = [item.get("payload") or {} for item in attachments if item.get("type") == "contact"]
    if len(contacts) != 1:
        return None
    contact = contacts[0]
    vcard, signature = contact.get("vcf_info"), contact.get("hash")
    if (contact.get("max_info") or {}).get("user_id") != uid or not isinstance(vcard, str) or not isinstance(signature, str):
        return None
    vcard = vcard.replace(r"\r\n", "\r\n")
    expected = hmac.new(store.token.encode(), vcard.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected.encode(), signature.encode()):
        return None
    numbers = re.findall(r"^TEL(?:;[^:\r\n]*)?:\+?([1-9][0-9]{7,14})\r?$", vcard, re.MULTILINE | re.IGNORECASE)
    return "+" + numbers[0] if len(numbers) == 1 else None


def advance(store, db, owner, uid, action, callback, profile, contact=None):
    existing = db.execute("SELECT * FROM dialogs_draft WHERE owner=? AND expires>?",
                          (owner, store.now())).fetchone()
    if action == "/chat":
        state = {"step": "category"}
    else:
        if not existing:
            return "Начните новую заявку командой /book.", None
        state = (json.loads(existing["data"]) if store.demo else unseal(store.contacts_cipher, existing["data"]))
        if not state:
            return "Начните новую заявку командой /book.", None
        if callback:
            nonce, separator, action = action.partition(":")
            if not separator or nonce != existing["nonce"]:
                return None, None
    def contact_step():
        preferences = store.preferences(db, owner) if not store.demo else {}
        if preferences.get("contact") and store.contact_status(db, owner) and profile.get("display_name"):
            state.update(step="review", use_saved=True, name=profile["display_name"],
                         phone=None, consent=preferences["notifications"])
        else:
            state.update(step="consent" if store.demo else "contact_consent", use_saved=False)

    step = state["step"]
    if action == "cancel":
        db.execute("DELETE FROM dialogs_draft WHERE owner=?", (owner,))
        return "Черновик заявки отменён.", None
    previous = {"service": "category", "date": "service", "time": "date", "contact_consent": "time",
                "name": "contact_consent", "phone": "name", "consent": "date",
                "review": "date" if state.get("use_saved") else "consent"}
    if step == "date" and action in {"next_dates", "previous_dates"} and callback:
        state["offset"] = max(0, min((6 if store.demo else store.horizon) // 7 * 7,
                                    state.get("offset", 0) + (7 if action == "next_dates" else -7)))
    elif step == "time" and action in {"next_times", "previous_times"} and callback:
        state["time_offset"] = max(0, min(80, state.get("time_offset", 0) +
                                         (16 if action == "next_times" else -16)))
    elif action == "back":
        state["step"] = previous.get(step, "category")
    elif step == "category" and action in CATEGORIES:
        state.update(category=action, step="service")
    elif step == "service" and action in SERVICES and SERVICES[action]["category_id"] == state["category"]:
        state.update(service=action, step="date")
    elif step == "date" and callback and (action == "flexible" or re.fullmatch(r"\d{4}-\d{2}-\d{2}", action)):
        state.update(date=None if action == "flexible" else action, time=None, time_offset=0, step="time")
        if action == "flexible":
            contact_step()
    elif step == "time" and callback and re.fullmatch(r"\d{2}:\d{2}", action):
        state.update(time=action)
        contact_step()
    elif step == "contact_consent" and action == "agree":
        store.set_preferences(db, owner, contact=True)
        state["step"] = "name"
    elif step == "name" and action == "use_name" and profile.get("display_name"):
        state.update(name=profile["display_name"], step="phone")
    elif step == "name" and not callback and 1 <= len(action) <= 80:
        state.update(name=action, step="phone")
    elif step == "phone" and not callback:
        if contact or re.fullmatch(r"\+[1-9][0-9]{7,14}", action):
            state.update(phone=contact or action, phone_verified=bool(contact), step="consent")
    elif step == "consent" and action in {"yes", "no"}:
        state.update(consent=action == "yes", step="review")
        if not store.demo:
            store.set_preferences(db, owner, notifications=state["consent"])
    elif step == "review" and action == "submit":
        try:
            form = Booking(service_id=state["service"], requested_date=state.get("date"),
                           requested_time=state.get("time"), flexible=state.get("date") is None,
                           idempotency_key=existing["nonce"], notification_consent=state["consent"],
                           contact_name=state.get("name"), contact_phone=state.get("phone"),
                           contact_consent=not store.demo, use_saved_contact=bool(state.get("use_saved")),
                           use_profile_preferences=bool(state.get("use_saved")))
            row = store.create(db, owner, form, "bot", uid, profile,
                               state["phone"] if state.get("phone_verified") else None)
        except (HTTPException, ValidationError) as error:
            message = error.detail["message"] if isinstance(error, HTTPException) else "Проверьте данные заявки."
            return message, keyboard(existing["nonce"], [("back", "Назад"), ("cancel", "Отменить")])
        db.execute("DELETE FROM dialogs_draft WHERE owner=?", (owner,))
        delivery = db.execute("SELECT status FROM outbox WHERE booking=? AND kind='client_received'",
                              (row["id"],)).fetchone()
        if delivery["status"] == "queued":
            return None, None
        return f"{'Тестовая заявка' if store.demo else 'Заявка'} принята. Время ожидает согласования.", [
            [app_button("Мои записи", "profile")]]
    nonce = secrets.token_urlsafe(15)
    step = state["step"]
    choices = []
    if step == "category":
        text = "Выберите категорию."
        choices = [(key, category["name"]) for key, category in CATEGORIES.items()]
    elif step == "service":
        text = "Выберите услугу."
        choices = [(key, f"{service['name']} · {service['display_price']}") for key, service in SERVICES.items()
                   if service["category_id"] == state["category"]]
    elif step == "date":
        text = "Выберите желаемую дату. Время подтверждает Елена."
        day = datetime.fromtimestamp(store.now(), MOSCOW).date()
        horizon = 6 if store.demo else store.horizon
        offset = state.get("offset", 0)
        choices = [((day + timedelta(days=n)).isoformat(), (day + timedelta(days=n)).strftime("%d.%m"))
                   for n in range(offset, min(offset + 7, horizon + 1))]
        if offset:
            choices.append(("previous_dates", "Предыдущие даты"))
        if offset + 7 <= horizon:
            choices.append(("next_dates", "Следующие даты"))
        choices.append(("flexible", "Подберём вместе"))
    elif step == "time":
        slots = availability(db, store.mode, SERVICES[state["service"]], date.fromisoformat(state["date"]), store.now())
        text = "Выберите желаемое время по Москве." if slots["times"] else "На этот день окон нет. Выберите другую дату."
        offset = min(state.get("time_offset", 0), max(0, (len(slots["times"]) - 1) // 16 * 16))
        choices = [(slot, slot) for slot in slots["times"][offset:offset + 16]]
        if offset:
            choices.append(("previous_times", "Предыдущее время"))
        if offset + 16 < len(slots["times"]):
            choices.append(("next_times", "Следующее время"))
    elif step == "contact_consent":
        text = "Согласны передать имя и номер Елене Крупской для связи и согласования визита?"
        choices = [("agree", "Согласен(на)")]
    elif step == "name":
        text = "Как к вам обращаться?"
        if profile.get("display_name"):
            choices = [("use_name", profile["display_name"])]
    elif step == "phone":
        text = "Укажите телефон в международном формате, начиная с +."
    elif step == "consent":
        text = "Получать подтверждение и напоминание в MAX?"
        choices = [("yes", "Получать"), ("no", "Без уведомлений")]
    else:
        service = SERVICES[state["service"]]
        text = (("ДЕМО · " if store.demo else "") + f"{service['name']} · {service['display_price']}\n"
                + (f"{state['date']} · {state['time']} (Москва)" if state.get("date") else "Подберём вместе")
                + "\nВремя согласовывает Елена.")
        choices = [("submit", "Отправить заявку")]
    if step != "category":
        choices.append(("back", "Назад"))
    choices.append(("cancel", "Отменить"))
    data = json.dumps(state) if store.demo else seal(store.contacts_cipher, state)
    db.execute("INSERT OR REPLACE INTO dialogs_draft VALUES(?,?,?,?)",
               (owner, nonce, data, store.now() + 1800))
    buttons = keyboard(nonce, choices)
    if step == "phone":
        buttons.insert(0, [{"type": "request_contact", "text": "Поделиться номером из MAX"}])
    return text, buttons


def handle(store, db, update):
    found = identity(update)
    if not found:
        return None
    uid, event_id, text, callback, user = found
    now = store.now()
    owner = store.owner(uid)
    kind = update["update_type"]
    key = store.digest("update", f"{uid}:{kind}:{event_id}")
    if not db.execute("INSERT OR IGNORE INTO seen VALUES(?,?)", (key, now + TTL)).rowcount:
        return None
    if kind in {"bot_stopped", "dialog_removed"}:
        db.execute("DELETE FROM dialogs WHERE owner=?", (owner,))
        db.execute("DELETE FROM dialogs_draft WHERE owner=?", (owner,))
        store.revoke_route(db, owner)
        return None
    text = text.strip()[:500] if isinstance(text, str) else ""
    cb_id = callback.get("callback_id")
    if (text == "/test_id" and kind == "message_created" and store.demo
            and store.updates == "webhook" and store.test_id_collection):
        try:
            store.limit(db, "test_id:" + owner, 3, 3600)
        except HTTPException:
            return None
        return uid, None, f"Ваш ID для списка тестового доступа: {uid}", None
    if text.startswith("/admin_bind "):
        code = os.getenv("ADMIN_PAIRING_CODE", "")
        try:
            store.limit(db, "pair:" + owner, 5, 3600)
            store.limit(db, "pair:global", 30, 3600)
        except HTTPException:
            return uid, None, "Привязка недоступна.", None
        active = db.execute("SELECT 1 FROM admin WHERE revoked IS NULL").fetchone()
        digest = store.digest("pairing", code)
        if len(code) >= 24 and not active and hmac.compare_digest(code.encode(), text[12:].encode()):
            if db.execute("INSERT OR IGNORE INTO pairing VALUES(?,?)", (digest, now)).rowcount:
                db.execute("INSERT INTO admin(recipient,bound) VALUES(?,?)", (str(uid), now))
                return uid, None, "Личный диалог привязан. Проверьте доставку с сервера.", None
        return uid, None, "Привязка недоступна.", None
    binding = tested_binding(db, uid)
    if not store.can_book(uid):
        return uid, cb_id, "Запись на посещение пока недоступна.", [[app_button("Открыть каталог", "services")]]
    db.execute("INSERT OR REPLACE INTO dialogs VALUES(?,?)", (owner, now + TTL))
    profile = store.profile(user) if not store.demo else {}
    payload = callback.get("payload")
    if isinstance(payload, str) and payload.startswith(("a1:", "c1:")):
        message, buttons, edit = handle_action(store, db, uid, owner, payload)
        return uid, cb_id, message, buttons, edit
    if text == "/admin_confirm" or text.startswith("/admin_confirm "):
        if not binding:
            return uid, cb_id, "Откройте каталог ELENIUM.", [[app_button("Открыть каталог", "services")]]
        match = re.fullmatch(r"/admin_confirm ([0-9a-f]{16}) ([1-9][0-9]{0,8})", text)
        if not match:
            return uid, None, "Откройте карточку заявки и выберите «Подтвердить запись».", None
        ok = store.confirm(db, match[1], int(match[2]))
        return uid, None, "Визит подтверждён." if ok else "Подтверждение недоступно.", None
    if payload == "save_profile_phone" and not store.demo:
        db.execute("INSERT OR REPLACE INTO contact_exchanges VALUES(?,?)", (owner, now + 600))
        return uid, cb_id, "Поделитесь своим телефоном, чтобы сохранить его для заявок ELENIUM.", [[
            {"type": "request_contact", "text": "Поделиться номером из MAX"}]]
    exchange = db.execute("SELECT 1 FROM contact_exchanges WHERE owner=? AND expires>?", (owner, now)).fetchone()
    attachments = ((update.get("message") or {}).get("body") or {}).get("attachments") or []
    if exchange and not store.demo and kind == "message_created" and any(item.get("type") == "contact" for item in attachments):
        phone = native_phone(store, update, uid)
        if not phone:
            return uid, None, "MAX не подтвердил принадлежность номера. Поделитесь своим номером или введите его в профиле.", None
        store.save_contact(db, owner, phone, True)
        db.execute("DELETE FROM contact_exchanges WHERE owner=?", (owner,))
        return uid, None, "Номер сохранён. Откройте профиль, чтобы проверить контакт.", [[
            app_button("Открыть профиль", "profile")]]
    if text == "/notifications_off":
        return uid, None, "Отключить уведомления о текущих заявках?", [[
            {"type": "callback", "text": "Отключить", "payload": "notifications_off"}]]
    payload = callback.get("payload")
    if payload == "notifications_off":
        store.set_preferences(db, owner, notifications=False)
        return uid, cb_id, "Уведомления отключены.", None
    if payload == "book_in_chat" or text == "/chat":
        response, buttons = advance(store, db, owner, uid, "/chat", False, profile)
    elif kind == "bot_started" or text in {"/start", "/menu", "/help", "/book"}:
        response = WELCOME if text != "/help" else "Выберите услугу и отправьте заявку. Время подтверждает Елена."
        if not store.demo and profile.get("first_name") and text != "/help":
            response = f"{profile['first_name']}, {WELCOME[0].lower() + WELCOME[1:]}"
        if store.demo:
            response += "\nДемонстрационный режим."
        buttons = [[app_button("Открыть мини-приложение", "booking")],
                   [{"type": "callback", "text": "Записаться в чате", "payload": "book_in_chat"}]]
        if not store.demo:
            buttons.append([{"type": "callback", "text": "Сохранить телефон для заявок", "payload": "save_profile_phone"}])
        if binding:
            buttons.insert(0, [app_button("Управление записями", "admin")])
    elif isinstance(payload, str) or db.execute("SELECT 1 FROM dialogs_draft WHERE owner=?", (owner,)).fetchone():
        response, buttons = advance(store, db, owner, uid, payload if isinstance(payload, str) else text, bool(callback), profile, None if store.demo else native_phone(store, update, uid))
    else:
        response, buttons = "Для записи отправьте /book.", [[app_button("Открыть мини-приложение", "home")]]
    return uid, cb_id, response, buttons
