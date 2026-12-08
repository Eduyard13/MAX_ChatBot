"""Authenticated native MAX booking actions. Payloads contain no personal data."""
import hmac
import re
import secrets
from datetime import datetime

from fastapi import HTTPException

from .store import MOSCOW, Schedule

ADMIN_ACTIONS = {
    "confirm": "Подтвердить запись", "propose": "Предложить другое время",
    "reject": "Отклонить заявку", "admin_cancel": "Отменить запись",
}
CLIENT_ACTIONS = {
    "accept": "Подтвердить предложенное время", "request_other": "Выбрать другое время",
}


def tested_binding(db, uid):
    return db.execute("SELECT id FROM admin WHERE recipient=? AND revoked IS NULL AND tested IS NOT NULL",
                      (str(uid),)).fetchone()


def action_button(store, row, scope, principal, action, label):
    body = f"{scope}:{action}:{row['id']}:{store.version(row)}"
    tag = store.digest("callback", f"{principal}:{body}")[:24]
    return {"type": "callback", "text": label, "payload": f"{body}:{tag}"}


def admin_buttons(store, row, binding):
    choices = {
        "requested": ("confirm", "propose", "reject") if row["requested_at"] else ("propose", "reject"),
        "confirmed": ("propose", "admin_cancel"), "proposed": ("reject",),
    }.get(row["status"], ())
    return [[action_button(store, row, "a1", binding, action, ADMIN_ACTIONS[action])] for action in choices]


def client_buttons(store, row):
    return [[action_button(store, row, "c1", row["owner"], action, label)]
            for action, label in CLIENT_ACTIONS.items()]


def draft_buttons(store, row, binding, nonce):
    return [[action_button(store, row, "a1", binding, action, label)]
            for action, label in (("commit_" + nonce, "Подтвердить действие"), ("discard_" + nonce, "Отмена"))]


def handle_action(store, db, uid, owner, payload):
    match = re.fullmatch(r"(a1|c1):([a-z_0-9]{1,23}):([0-9a-f]{16}):([1-9][0-9]{0,8}):([a-f0-9]{24})", payload)
    if not match:
        return "Эта кнопка больше недоступна.", None, False
    scope, action, bid, version, tag = match.groups()
    binding = tested_binding(db, uid) if scope == "a1" else None
    if scope == "a1" and not binding:
        return "Это действие недоступно.", None, False
    principal = binding["id"] if binding else owner
    expected = store.digest("callback", f"{principal}:{payload.rsplit(':', 1)[0]}")[:24]
    if not hmac.compare_digest(expected, tag):
        return "Это действие недоступно.", None, False
    row = db.execute("SELECT * FROM bookings WHERE id=? AND mode=? AND expires>?",
                     (bid, store.mode, store.now())).fetchone()
    if not row or store.version(row) != int(version):
        return "Заявка уже изменилась. Откройте актуальную карточку.", None, False
    try:
        if scope == "c1" and action in CLIENT_ACTIONS and row["owner"] == owner:
            result = store.transition(db, row, action, int(version))
            return ("Визит подтверждён." if result["status"] == "confirmed"
                    else "Предложение отклонено. Укажите другое время в профиле."), None, True
        if scope != "a1":
            return "Это действие недоступно.", None, False
        return admin_action(store, db, row, principal, action)
    except HTTPException as error:
        return error.detail["message"], None, False


def card_summary(row, title):
    visit = ("Время подберём вместе" if not row["requested_at"] else
             datetime.fromtimestamp(row["requested_at"], MOSCOW).strftime("%d.%m.%Y в %H:%M (Москва)"))
    return f"{title}\n{row['service_name']} · {row['price']}\n{visit}"


def admin_action(store, db, row, binding, action):
    version = store.version(row)
    if action == "confirm":
        result = store.transition(db, row, action, version)
        return card_summary(result, "Запись подтверждена."), admin_buttons(store, result, binding), True
    if action in {"propose", "reject", "admin_cancel"}:
        nonce = secrets.token_hex(5)
        db.execute("INSERT OR REPLACE INTO admin_drafts VALUES(?,?,?,?,?,?,?)",
                   (binding, row["id"], version, action, None, store.now() + 900, nonce))
        if action == "propose":
            discard = action_button(store, row, "a1", binding, "discard_" + nonce, "Отмена")
            return "Введите новую дату и время по Москве в формате ГГГГ-ММ-ДД ЧЧ:ММ.", [[discard]], False
        prompt = "Отклонить заявку?" if action == "reject" else "Отменить подтверждённую запись?"
        return prompt, draft_buttons(store, row, binding, nonce), False
    draft = db.execute("""SELECT * FROM admin_drafts WHERE binding=? AND booking=?
                          AND revision=? AND expires>?""",
                       (binding, row["id"], version, store.now())).fetchone()
    if not draft:
        return "Черновик истёк. Откройте актуальную карточку.", None, False
    if action == "discard_" + draft["nonce"]:
        db.execute("DELETE FROM admin_drafts WHERE binding=?", (binding,))
        return "Действие отменено.", None, True
    if action != "commit_" + draft["nonce"]:
        return "Это действие недоступно.", None, False
    result = store.transition(db, row, draft["action"], version, draft["visit"])
    db.execute("DELETE FROM admin_drafts WHERE binding=?", (binding,))
    status_text = {"proposed": "Новое время предложено.", "rejected": "Заявка отклонена.",
                   "cancelled": "Запись отменена."}
    return card_summary(result, status_text[result["status"]]), admin_buttons(store, result, binding), True


def admin_time(store, db, binding, text):
    draft = db.execute("""SELECT * FROM admin_drafts WHERE binding=? AND action='propose'
                          AND expires>?""", (binding, store.now())).fetchone()
    if not draft:
        return None
    row = db.execute("SELECT * FROM bookings WHERE id=? AND mode=? AND expires>?",
                     (draft["booking"], store.mode, store.now())).fetchone()
    if not row or store.version(row) != draft["revision"]:
        return "Заявка уже изменилась.", None
    date, _, time = text.partition(" ")
    try:
        visit = store.schedule(Schedule(requested_date=date, requested_time=time), row["expires"])
    except (HTTPException, ValueError):
        return "Укажите допустимую дату и время по Москве: ГГГГ-ММ-ДД ЧЧ:ММ.", None
    nonce = secrets.token_hex(5)
    db.execute("UPDATE admin_drafts SET visit=?,nonce=? WHERE binding=?", (visit, nonce, binding))
    buttons = draft_buttons(store, row, binding, nonce)
    buttons[0][0]["text"] = "Отправить предложение"
    when = datetime.fromtimestamp(visit, MOSCOW).strftime("%d.%m.%Y в %H:%M")
    return f"Предложить клиенту {when} (Москва)? Прежнее время будет снято.", buttons
