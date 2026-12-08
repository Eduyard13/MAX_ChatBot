import asyncio
import hmac
import logging
import secrets
from contextlib import asynccontextmanager, suppress
from datetime import date, datetime, timedelta
from typing import Annotated

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException

from . import bot
from .max_api import MaxAPI, dispatch
from .store import CATALOG, MEDIA, MOSCOW, ROOT, SERVICES, SLOTS, STUDIO, Booking, Change, Store, fail

COOKIE = "elenium_session"
LOG = logging.getLogger("elenium")


class Init(BaseModel):
    model_config = ConfigDict(extra="forbid")
    init_data: str = Field(max_length=8192)


def create_app(store=None, api=None):
    state = store or Store()
    lock = asyncio.Lock()
    identities = {}

    async def worker(client):
        while True:
            try:
                async with lock:
                    await dispatch(state, client)
                app.state.last_cycle = state.now()
            except Exception:
                LOG.error("Notification worker cycle failed")
            await asyncio.sleep(2)

    @asynccontextmanager
    async def lifespan(app):
        nonlocal api
        state.initialize()
        managed = api is None and state.updates == "webhook"
        if managed:
            api = MaxAPI(state.token)
        task = asyncio.create_task(worker(api))
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            if managed:
                await api.client.aclose()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.last_cycle = None

    @app.middleware("http")
    async def guard(request, call_next):
        if request.method in {"POST", "PATCH", "DELETE"}:
            size = request.headers.get("content-length", "")
            if not size.isdecimal() or len(size) > 5 or int(size) > 16384:
                return error(413, "body_size", "Недопустимый размер запроса.")
            if request.url.path.startswith("/api/"):
                origin = request.headers.get("origin")
                expected = state.origin or f"{request.url.scheme}://{request.url.netloc}"
                if origin != expected or request.headers.get("sec-fetch-site") == "cross-site":
                    return error(403, "origin", "Запрос отклонён.")
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith(("/api/", "/webhooks/")):
            response.headers["Cache-Control"] = "no-store"
        return response

    def error(status, code, message):
        return JSONResponse({"code": code, "message": message}, status_code=status)

    @app.exception_handler(HTTPException)
    async def http_error(_, exc):
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        return error(exc.status_code, detail.get("code", "http_error"), detail.get("message", "Запрос недоступен."))

    @app.exception_handler(RequestValidationError)
    async def validation_error(_, exc):
        return error(422, "validation", "Проверьте заполненные поля.")

    def who(db, request):
        token = request.cookies.get(COOKIE, "")
        digest = state.digest("session", token)
        session = db.execute("SELECT * FROM sessions WHERE token=? AND expires>?", (digest, state.now())).fetchone()
        if not session:
            fail(401, "session", "Откройте приложение заново.")
        identity = identities.get(digest)
        uid = identity[0] if identity and identity[1] > state.now() else None
        return session["owner"], uid

    def session_response(token):
        response = JSONResponse({"authenticated": True})
        response.set_cookie(COOKIE, token, max_age=86400, httponly=True,
                            secure=bool(state.origin), samesite="lax")
        return response

    @app.get("/healthz")
    def health():
        with state.connect() as db:
            db.execute("SELECT 1 FROM bookings LIMIT 1").fetchone()
        last = app.state.last_cycle
        if last is None or state.now() - last > 45:
            return error(503, "worker", "Сервис запускается или очередь временно недоступна.")
        return {"ok": True}

    @app.get("/api/config")
    def config():
        return {"demo": state.demo, "client_notifications": state.client_enabled, "timezone": str(MOSCOW)}

    @app.get("/api/catalog")
    def catalog():
        return CATALOG

    @app.get("/api/studio")
    def studio():
        return STUDIO

    @app.get("/api/media")
    def media():
        return {**MEDIA, "photos": [photo for photo in MEDIA["photos"]
                                    if (ROOT / "frontend/dist" / photo["path"]).is_file()]}

    @app.post("/api/auth/demo")
    async def demo(request: Request):
        if not state.demo:
            fail(404, "demo_off", "Демонстрационный режим выключен.")
        with state.connect(True) as db:
            try:
                who(db, request)
                return {"authenticated": True}
            except HTTPException:
                state.limit(db, "demo:" + state.digest("ip", request.client.host), 50, 3600)
                return session_response(state.session(db, state.digest("guest", secrets.token_hex(24)), "guest"))

    @app.post("/api/auth/max")
    async def max_session(payload: Init, request: Request):
        with state.connect(True) as db:
            state.limit(db, "auth:" + state.digest("ip", request.client.host), 50, 600)
        uid, signature = state.validate_init(payload.init_data)
        with state.connect(True) as db:
            owner = state.owner(uid)
            try:
                existing, existing_uid = who(db, request)
            except HTTPException:
                existing, existing_uid = None, None
            if existing == owner and existing_uid == uid:
                return {"authenticated": True}
            if not db.execute("INSERT OR IGNORE INTO seen VALUES(?,?)",
                              (state.digest("init", signature), state.now() + 660)).rowcount:
                fail(409, "replay", "Закройте и заново откройте приложение в MAX.")
            token = state.session(db, owner, "max")
            for key, value in list(identities.items()):
                if value[1] <= state.now():
                    identities.pop(key, None)
            identities[state.digest("session", token)] = (uid, state.now() + 86400)
            return session_response(token)

    @app.get("/api/availability")
    def availability(date: Annotated[date, Query()], service_id: str):
        if service_id not in SERVICES:
            fail(422, "unknown_service", "Выберите услугу.")
        now = datetime.fromtimestamp(state.now(), MOSCOW)
        if date < now.date() or date > now.date() + timedelta(days=6):
            fail(422, "invalid_date", "Выберите дату в течение ближайших семи дней.")
        times = [slot for slot in SLOTS if date > now.date() or slot > now.strftime("%H:%M")]
        return {"demo": state.demo, "times": times if state.demo else []}

    @app.post("/api/bookings")
    async def create(payload: Booking, request: Request):
        async with lock:
            with state.connect(True) as db:
                owner, uid = who(db, request)
                return state.public(db, state.create(db, owner, payload, "mini_app", uid))

    @app.get("/api/bookings")
    def bookings(request: Request):
        with state.connect() as db:
            owner, _ = who(db, request)
            rows = db.execute("SELECT * FROM bookings WHERE owner=? AND mode=? AND expires>? ORDER BY created DESC",
                              (owner, state.mode, state.now())).fetchall()
            return [state.public(db, row) for row in rows]

    @app.get("/api/bookings/{bid}")
    def detail(bid: str, request: Request):
        with state.connect() as db:
            owner, _ = who(db, request)
            return state.public(db, state.find(db, owner, bid))

    @app.patch("/api/bookings/{bid}")
    async def change(bid: str, payload: Change, request: Request):
        async with lock:
            with state.connect(True) as db:
                owner, _ = who(db, request)
                return state.public(db, state.change(db, state.find(db, owner, bid), payload))

    @app.post("/api/notifications/off")
    async def notifications_off(request: Request):
        async with lock:
            with state.connect(True) as db:
                owner, _ = who(db, request)
                state.revoke_route(db, owner)
        return {"ok": True}

    @app.post("/webhooks/max")
    async def webhook(request: Request):
        supplied = request.headers.get("x-max-bot-api-secret", "")
        if state.updates != "webhook" or not hmac.compare_digest(supplied.encode(), state.webhook.encode()):
            fail(403, "webhook", "Запрос отклонён.")
        try:
            update = await request.json()
        except ValueError:
            fail(422, "webhook", "Некорректное событие.")
        if not isinstance(update, dict):
            fail(422, "webhook", "Некорректное событие.")
        async with lock:
            with state.connect(True) as db:
                result = bot.handle(state, db, update)
        if result and api:
            uid, callback_id, text, buttons = result
            if callback_id:
                await api.ack(callback_id)
            if text:
                await api.send(uid, text, buttons)
        return {"ok": True}

    dist = ROOT / "frontend/dist"
    if (dist / "assets").exists():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/{path:path}")
    def frontend(path: str):
        if path not in {"", "home", "services", "booking", "profile"} or not (dist / "index.html").is_file():
            fail(404, "not_found", "Страница не найдена.")
        return FileResponse(dist / "index.html")

    return app


app = create_app()
