import argparse
import asyncio
import json

from .max_api import UPDATES, MaxAPI, recipient
from .store import Store


async def run(args):
    store = Store()
    store.initialize()
    if args.command in {"status", "revoke", "retry", "pending", "drop-client-routes", "replan"}:
        with store.connect(True) as db:
            if args.command == "status":
                print(json.dumps({row["status"]: row["n"] for row in db.execute(
                    "SELECT status, count(*) n FROM outbox GROUP BY status")}))
                for row in db.execute("SELECT id,booking,kind,status,error FROM outbox WHERE error IS NOT NULL"):
                    print(dict(row))
            elif args.command == "pending":
                for row in db.execute("""SELECT id,revision FROM bookings WHERE status='requested' AND mode=?
                                       AND requested_at>? AND expires>?""", (store.mode, store.now(), store.now())):
                    print(f"/admin_confirm {row['id']} {row['revision']}")
            elif args.command == "drop-client-routes":
                if store.client_enabled or store.reminders:
                    raise SystemExit("Сначала отключите клиентскую доставку и перезапустите сервис.")
                db.execute("DELETE FROM routes")
                db.execute("UPDATE outbox SET status='superseded' WHERE kind!='new_booking' AND status='queued'")
            elif args.command == "replan":
                now = store.now()
                for row in db.execute("""SELECT o.id, b.requested_at FROM outbox o JOIN bookings b ON b.id=o.booking
                                        WHERE o.kind='client_reminder' AND o.status='queued' AND b.mode=?
                                        AND o.revision=b.revision AND b.status!='cancelled' AND b.requested_at>?""",
                                      (store.mode, now)).fetchall():
                    remaining = row["requested_at"] - now
                    if remaining <= 120:
                        db.execute("UPDATE outbox SET status='skipped',error='too_close' WHERE id=?", (row["id"],))
                    else:
                        due = row["requested_at"] - store.lead if remaining > store.lead else now + remaining // 2
                        db.execute("UPDATE outbox SET due=? WHERE id=?", (due, row["id"]))
            elif args.command == "revoke":
                db.execute("UPDATE admin SET revoked=? WHERE revoked IS NULL", (store.now(),))
                db.execute("UPDATE outbox SET status='superseded' WHERE kind='new_booking' AND status='queued'")
            else:
                job = db.execute("SELECT * FROM outbox WHERE id=?", (args.job,)).fetchone()
                row = db.execute("SELECT * FROM bookings WHERE id=?", (job["booking"],)).fetchone() if job else None
                if not job or job["status"] not in {"failed","delivery_unknown"} or not recipient(store, db, job, row):
                    raise SystemExit("Повтор для этой задачи недоступен.")
                db.execute("UPDATE outbox SET status='queued',due=?,attempts=0,error=NULL WHERE id=?",
                           (store.now(), args.job))
        return
    if store.updates != "webhook":
        raise SystemExit("Сначала настройте режим webhook.")
    api = MaxAPI(store.token)
    try:
        if args.command == "test":
            with store.connect() as db:
                binding = db.execute("SELECT * FROM admin WHERE revoked IS NULL").fetchone()
            if not binding:
                raise SystemExit("Личный диалог ещё не привязан.")
            status, code, _ = await api.send(binding["recipient"], "ДЕМО · ELENIUM. Проверка личного диалога.")
            if status != "sent":
                raise SystemExit(f"MAX: {status} ({code})")
            with store.connect(True) as db:
                db.execute("UPDATE admin SET tested=? WHERE id=? AND revoked IS NULL", (store.now(), binding["id"]))
            print("MAX принял тестовое сообщение. Проверьте личный чат на телефоне.")
            return
        if args.command == "subscribe":
            current = await api.client.get("/subscriptions")
            if not current.is_success or current.json().get("subscriptions") != []:
                raise SystemExit("Проверьте существующие webhook-подписки в MAX перед регистрацией.")
            response = await api.client.post("/subscriptions", json={
                "url": store.origin + "/webhooks/max", "secret": store.webhook, "update_types": UPDATES})
        else:
            response = await api.client.get("/me")
        print(f"MAX HTTP {response.status_code}")
        if not response.is_success:
            raise SystemExit(1)
    finally:
        await api.client.aclose()


parser = argparse.ArgumentParser()
sub = parser.add_subparsers(dest="command", required=True)
for command in ("status", "pending", "revoke", "test", "subscribe", "me", "drop-client-routes", "replan"):
    sub.add_parser(command)
retry = sub.add_parser("retry")
retry.add_argument("job", type=int)
retry.add_argument("--accept-duplicate-risk", action="store_true", required=True)
if __name__ == "__main__":
    asyncio.run(run(parser.parse_args()))
