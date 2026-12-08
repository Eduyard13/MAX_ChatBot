"""Loopback-only visual fixture. Run with uvicorn --app-dir tests visual_v15:app."""
import os
import tempfile
from pathlib import Path

from cryptography.fernet import Fernet

os.environ["DEMO_MODE"] = "false"
os.environ["CONTACT_ENCRYPTION_KEY"] = Fernet.generate_key().decode()

from backend.main import create_app
from datetime import datetime, timedelta

from backend.calendar import at, MOSCOW
from backend.store import Booking, Store

fixture_dir = tempfile.TemporaryDirectory(prefix="elenium-v15-visual-")
store = Store(Path(fixture_dir.name) / "visual.sqlite3")
store.initialize()
store.production = store.admin_enabled = True
store.token = "local-visual-fixture"
owner = store.owner(42)
with store.connect(True) as db:
    db.execute("INSERT INTO admin(recipient,bound,tested) VALUES('310',?,?)", (store.now(), store.now()))
    db.execute("INSERT INTO calendar_settings VALUES('live',60)")
    db.executemany("INSERT INTO calendar_hours VALUES('live',?,600,1260)", [(day,) for day in range(7)])
    db.execute("INSERT INTO calendar_durations VALUES('live','svc-001',60)")
    row = store.create(db, owner, Booking(
        service_id="svc-001", flexible=True, contact_name="Анна Проверочная",
        contact_phone="+79990000001", contact_consent=True, idempotency_key="visual-fixture-001",
    ), "mini_app", 42)
    tomorrow = datetime.fromtimestamp(store.now(), MOSCOW).date() + timedelta(days=1)
    store.transition(db, row, "propose", store.version(row), at(tomorrow, 840))
    store.create(db, owner, Booking(
        service_id="svc-002", requested_date=tomorrow.isoformat(), requested_time="16:00",
        contact_name="Анна Проверочная", contact_phone="+79990000001", contact_consent=True,
        idempotency_key="visual-fixture-002",
    ), "mini_app", 42)

app = create_app(store)
