"""Authenticated native MAX booking actions. Payloads contain no personal data."""
import hmac
import re
import secrets

from fastapi import HTTPException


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
    from .max_api import app_button
    buttons = [[app_button(ADMIN_ACTIONS[action], "admin_" + row["id"]) if action == "propose"
             else action_button(store, row, "a1", binding, action, ADMIN_ACTIONS[action])] for action in choices]
    if choices:
        buttons.append([app_button("Открыть заявку", "adminv_" + row["id"])])
    return buttons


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
            return ("Визит подтверждён." if action == "accept" else
                    "Предложение отклонено. " + ("Исходное время сохранено." if result["status"] == "confirmed"
                                                 else "Укажите другое время в профиле.")), None, True
        if scope != "a1":
            return "Это действие недоступно.", None, False
        return admin_action(store, db, row, principal, action)
    except HTTPException as error:
        if scope == "a1" and error.detail["code"] == "setup_required":
            from .max_api import app_button
            return error.detail["message"], [[app_button("Открыть заявку", "adminv_" + bid)]], False
        return error.detail["message"], None, False


def admin_action(store, db, row, binding, action):
    version = store.version(row)
    if action == "confirm":
        store.transition(db, row, action, version)
        return None, None, True
    if action == "propose":
        from .max_api import app_button
        return "Выберите новое время в календаре.", [[app_button("Открыть календарь", "admin_" + row["id"])]], False
    if action in {"reject", "admin_cancel"}:
        nonce = secrets.token_hex(5)
        db.execute("INSERT OR REPLACE INTO admin_drafts VALUES(?,?,?,?,?,?,?)",
                   (binding, row["id"], version, action, None, store.now() + 900, nonce))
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
    store.transition(db, row, draft["action"], version, draft["visit"])
    db.execute("DELETE FROM admin_drafts WHERE binding=?", (binding,))
    return "Действие выполнено. Карточка заявки обновляется.", None, True
