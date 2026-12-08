import hmac
import json
import os
import re
import secrets
from datetime import datetime, timedelta

from fastapi import HTTPException
from pydantic import ValidationError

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
    return uid, str(event_id), body.get("text") or "", callback


def keyboard(nonce, choices):
    return [[{"type": "callback", "text": label, "payload": f"{nonce}:{key}"}] for key, label in choices]


def advance(store, db, owner, uid, action, callback):
    existing = db.execute("SELECT * FROM dialogs_draft WHERE owner=? AND expires>?",
                          (owner, store.now())).fetchone()
    if action == "/chat":
        state = {"step": "category"}
    else:
        if not existing:
            return "Начните новую заявку командой /book.", None
        state = json.loads(existing["data"])
        if callback:
            nonce, separator, action = action.partition(":")
            if not separator or nonce != existing["nonce"]:
                return None, None
    step = state["step"]
    if action == "cancel":
        db.execute("DELETE FROM dialogs_draft WHERE owner=?", (owner,))
        return "Черновик заявки отменён.", None
    previous = {"service": "category", "date": "service", "time": "date", "contact_consent": "time",
                "name": "contact_consent", "phone": "name", "consent": "date", "review": "consent"}
    if action == "back":
        state["step"] = previous.get(step, "category")
    elif step == "category" and action in CATEGORIES:
        state.update(category=action, step="service")
    elif step == "service" and action in SERVICES and SERVICES[action]["category_id"] == state["category"]:
        state.update(service=action, step="date")
    elif step == "date" and (action == "flexible" or re.fullmatch(r"\d{4}-\d{2}-\d{2}", action)):
        state.update(date=None if action == "flexible" else action, time=None,
                     step=("consent" if store.demo else "contact_consent") if action == "flexible" else "time")
    elif step == "time" and re.fullmatch(r"\d{2}:\d{2}", action):
        state.update(time=action, step="consent" if store.demo else "contact_consent")
    elif step == "contact_consent" and action == "agree":
        state["step"] = "name"
    elif step == "name" and not callback and 1 <= len(action) <= 80:
        state.update(name=action, step="phone")
    elif step == "phone" and not callback and re.fullmatch(r"\+[1-9]\d{7,14}", action):
        state.update(phone=action, step="consent")
    elif step == "consent" and action in {"yes", "no"}:
        state.update(consent=action == "yes", step="review")
    elif step == "review" and action == "submit":
        try:
            form = Booking(service_id=state["service"], requested_date=state.get("date"),
                           requested_time=state.get("time"), flexible=state.get("date") is None,
                           idempotency_key=existing["nonce"], notification_consent=state["consent"],
                           contact_name=state.get("name"), contact_phone=state.get("phone"),
                           contact_consent=not store.demo)
            row = store.create(db, owner, form, "bot", uid)
        except (HTTPException, ValidationError) as error:
            message = error.detail["message"] if isinstance(error, HTTPException) else "Проверьте данные заявки."
            return message, keyboard(existing["nonce"], [("back", "Назад"), ("cancel", "Отменить")])
        db.execute("DELETE FROM dialogs_draft WHERE owner=?", (owner,))
        delivery = db.execute("SELECT status FROM outbox WHERE booking=? AND kind='client_received'",
                              (row["id"],)).fetchone()
        if delivery["status"] == "queued":
            return None, None
        return f"{'Тестовая заявка' if store.demo else 'Заявка'} № {row['id']} принята. Время ожидает согласования.", [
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
        text = "Демонстрационное расписание. Выберите желаемую дату." if store.demo else "Укажите желаемую дату ГГГГ-ММ-ДД."
        day = datetime.fromtimestamp(store.now(), MOSCOW).date()
        choices = [((day + timedelta(days=n)).isoformat(), (day + timedelta(days=n)).strftime("%d.%m"))
                   for n in range(7)] if store.demo else []
        choices.append(("flexible", "Подберём вместе"))
    elif step == "time":
        text = "Выберите желаемое время по Москве." if store.demo else "Напишите желаемое время по Москве ЧЧ:ММ."
        choices = [(slot, slot) for slot in SLOTS] if store.demo else []
    elif step == "contact_consent":
        text = "Согласны передать имя и номер Елене Крупской для связи и согласования визита?"
        choices = [("agree", "Согласен(на)")]
    elif step == "name":
        text = "Как к вам обращаться?"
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
    db.execute("INSERT OR REPLACE INTO dialogs_draft VALUES(?,?,?,?)",
               (owner, nonce, json.dumps(state), store.now() + 1800))
    return text, keyboard(nonce, choices)


def handle(store, db, update):
    found = identity(update)
    if not found:
        return None
    uid, event_id, text, callback = found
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
    db.execute("INSERT OR REPLACE INTO dialogs VALUES(?,?)", (owner, now + TTL))
    text = text.strip()[:500] if isinstance(text, str) else ""
    cb_id = callback.get("callback_id")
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
    if text.startswith("/admin_confirm "):
        match = re.fullmatch(r"/admin_confirm ([0-9a-f]{16}) ([1-9][0-9]{0,8})", text)
        bound = db.execute("SELECT 1 FROM admin WHERE recipient=? AND revoked IS NULL AND tested IS NOT NULL",
                           (str(uid),)).fetchone()
        ok = bound and match and store.confirm(db, match[1], int(match[2]))
        return uid, None, "Визит подтверждён." if ok else "Подтверждение недоступно.", None
    if text == "/notifications_off":
        return uid, None, "Отключить уведомления о текущих заявках?", [[
            {"type": "callback", "text": "Отключить", "payload": "notifications_off"}]]
    payload = callback.get("payload")
    if payload == "notifications_off":
        store.revoke_route(db, owner)
        return uid, cb_id, "Уведомления отключены.", None
    if payload == "book_in_chat" or text == "/chat":
        response, buttons = advance(store, db, owner, uid, "/chat", False)
    elif kind == "bot_started" or text in {"/start", "/menu", "/help", "/book"}:
        response = WELCOME if text != "/help" else "Выберите услугу и отправьте заявку. Время подтверждает Елена."
        if store.demo:
            response += "\nДемонстрационный режим."
        buttons = [[app_button("Открыть мини-приложение", "booking")],
                   [{"type": "callback", "text": "Записаться в чате", "payload": "book_in_chat"}]]
    elif isinstance(payload, str) or db.execute("SELECT 1 FROM dialogs_draft WHERE owner=?", (owner,)).fetchone():
        response, buttons = advance(store, db, owner, uid, payload if isinstance(payload, str) else text, bool(callback))
    else:
        response, buttons = "Для записи отправьте /book.", [[app_button("Открыть мини-приложение", "home")]]
    return uid, cb_id, response, buttons
