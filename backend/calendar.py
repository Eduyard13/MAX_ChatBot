"""Moscow working hours and conservative occupancy for the studio's single calendar."""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

MOSCOW = ZoneInfo("Europe/Moscow")
REQUEST_TIMES = range(600, 1201, 120)


def at(day, minute):
    return int((datetime.combine(day, time(), MOSCOW) + timedelta(minutes=minute)).timestamp())


def intersects(left, right):
    return left[0] < right[1] and right[0] < left[1]


def duration_for(db, mode, service):
    row = db.execute("SELECT minutes FROM calendar_durations WHERE mode=? AND service=?",
                     (mode, service["id"])).fetchone()
    return row[0] if row else service["duration_minutes"]


def occupancy(db, mode, day, now, exclude=None, *, include_unknown=True):
    begin, end = at(day, 0), at(day, 1440)
    rows = db.execute("""SELECT id,status,requested_at,duration,held_start,held_duration FROM bookings
                         WHERE mode=? AND expires>? AND (status='confirmed' OR held_start IS NOT NULL)
                         AND (requested_at<? OR held_start<?)""", (mode, now, end, end))
    result = []
    for row in rows:
        if row["id"] == exclude:
            continue
        stamps = [(row["held_start"], row["held_duration"])]
        if row["status"] == "confirmed":
            stamps.append((row["requested_at"], row["duration"]))
        for start, duration in stamps:
            if start is None:
                continue
            if duration:
                interval = (start, start + duration * 60)
            elif include_unknown:
                start_day = datetime.fromtimestamp(start, MOSCOW).date()
                interval = (at(start_day, 0), at(start_day, 1440))
            else:
                continue
            if intersects(interval, (begin, end)):
                result.append(interval)
    return result


def availability(db, mode, service, day, now, *, minutes=None, exclude=None):
    row = db.execute("SELECT step FROM calendar_settings WHERE mode=?", (mode,)).fetchone()
    configured = row is not None
    working = [tuple(item) for item in db.execute(
        "SELECT start,end FROM calendar_hours WHERE mode=? AND weekday=?", (mode, day.weekday()))]
    exceptions = db.execute("SELECT kind,start,end FROM calendar_exceptions WHERE mode=? AND day=?",
                            (mode, day.isoformat())).fetchall()
    working.extend((e["start"], e["end"]) for e in exceptions if e["kind"] == "open")
    blocks = [(at(day, e["start"]), at(day, e["end"])) for e in exceptions if e["kind"] != "open"]
    blocks.extend(occupancy(db, mode, day, now, exclude))
    duration = minutes if minutes is not None else duration_for(db, mode, service)
    step = row["step"] if configured else 120
    if working:
        openings = {start for opening, end in working for start in range(opening, end, step)}
    elif not configured and mode == "demo":
        working, openings = [(600, 1440)], REQUEST_TIMES
    elif not configured:
        openings = REQUEST_TIMES
    else:
        openings = []
    times = []
    for minute in sorted(openings):
        start = at(day, minute)
        finish = start + (duration or 1) * 60
        if start <= now or any(intersects((start, finish), block) for block in blocks):
            continue
        if working and not any(opening <= minute and minute + (duration or 1) <= end for opening, end in working):
            continue
        times.append(f"{minute // 60:02}:{minute % 60:02}")
    return {"times": times, "minutes": duration, "configured": configured,
            "state": "available" if configured and duration and service["specialist_id"] else "request"}


def interval_available(db, mode, service, visit, now, *, minutes=None, exclude=None):
    moment = datetime.fromtimestamp(visit, MOSCOW)
    result = availability(db, mode, service, moment.date(), now, minutes=minutes, exclude=exclude)
    return moment.strftime("%H:%M") in result["times"], result
